"""Offline tests for the claw (no PWM hardware, no MQTT).

    python -m unittest tests.test_claw
"""
import unittest
from unittest import mock

import skillserver.claw as claw_mod
from skillserver.claw import Claw, FakePwm
from skillserver.safety import Stopped

CFG = {"enabled": True, "min_us": 1000, "max_us": 2000, "range_deg": 90,
       "open_deg": 90, "closed_deg": 0, "speed_dps": 60}


def fast():
    """Patch out the real-time waits so the tests run instantly."""
    return mock.patch.multiple(claw_mod, JUMP_SETTLE_S=0.0,
                               time=mock.Mock(sleep=lambda s: None,
                                              monotonic=claw_mod.time.monotonic))


class TestClaw(unittest.TestCase):
    def test_unknown_until_first_command_then_jumps(self):
        c = Claw(CFG, FakePwm())
        self.assertEqual(c.state, "unknown")
        with fast():
            self.assertTrue(c.move_to(0, lambda: None))
        self.assertEqual((c.state, c.us), ("closed", 1000))

    def test_open_close_ramp_and_noop(self):
        pwm = FakePwm()
        pwm.us = 1000                       # e.g. left closed by a previous run
        c = Claw(CFG, pwm)
        self.assertEqual(c.state, "closed")
        sent = []
        pwm.set_us = lambda us: sent.append(us)
        with fast():
            self.assertTrue(c.move_to(90, lambda: None))
        self.assertEqual(c.state, "open")
        self.assertEqual(sent[-1], 2000)
        # ramped: 90 deg at 60 deg/s in 20 ms steps = 75 steps, each ~13 us
        self.assertEqual(len(sent), 75)
        self.assertTrue(all(b > a for a, b in zip(sent, sent[1:])))
        with fast():
            self.assertFalse(c.move_to(90, lambda: None))   # already open

    def test_stop_mid_move_holds_where_it_got_to(self):
        pwm = FakePwm()
        pwm.us = 2000
        c = Claw(CFG, pwm)
        calls = {"n": 0}

        def check():
            calls["n"] += 1
            if calls["n"] > 30:
                raise Stopped("stop")
        with fast(), self.assertRaises(Stopped):
            c.move_to(0, check)
        self.assertEqual(c.state, "partly_open")
        self.assertEqual(pwm.us, c.us)       # the PWM holds the last pulse sent
        self.assertTrue(1000 < c.us < 2000)

    def test_clamped_and_bad_config(self):
        c = Claw(CFG, FakePwm())
        self.assertEqual((c.deg_to_us(-20), c.deg_to_us(500)), (1000, 2000))
        with self.assertRaises(ValueError):
            Claw({**CFG, "min_us": 300}, FakePwm())

    def test_open_claw_disabled_or_missing(self):
        self.assertIsNone(claw_mod.open_claw(None, dry_run=True))
        self.assertIsNone(claw_mod.open_claw({**CFG, "enabled": False}, dry_run=True))
        self.assertIsNotNone(claw_mod.open_claw(CFG, dry_run=True))
        with mock.patch.object(claw_mod, "Path") as P:     # no /sys/class/pwm/pwmchip0
            P.return_value.exists.return_value = False
            self.assertIsNone(claw_mod.open_claw(CFG, dry_run=False))


class TestServerClaw(unittest.TestCase):
    """The skill wired into the real server object (dry run, never connects)."""

    def setUp(self):
        from skillserver.server import SkillServer, load_config
        cfg = load_config()
        cfg["logging"] = {"file": "logs/test_claw.jsonl"}
        self.srv = SkillServer(cfg, dry_run=True)

    def tearDown(self):
        self.srv._logf.close()

    def test_offered_and_reported(self):
        s = self.srv
        self.assertIn("claw", [x["name"] for x in s.manifest()["skills"]])
        spec = s.specs["claw"]
        self.assertFalse(spec.bus_power)     # works with the leg servos unpowered
        self.assertEqual(s.heartbeat_msg()["claw"], "unknown")

    def test_skill_open_close_and_stop(self):
        s = self.srv
        with fast():
            r = s.skill_claw({"action": "close"})
            self.assertEqual((r["claw"], r["was"], r["moved"], r["pulse_us"]),
                             ("closed", "unknown", True, 1000))
            r = s.skill_claw({"action": "close"})
            self.assertFalse(r["moved"])
            r = s.skill_claw({"action": "open"})
            self.assertEqual((r["claw"], r["pulse_us"]), ("open", 2000))
            s.gate.freeze("estop")
            with self.assertRaises(Stopped):
                s.skill_claw({"action": "close"})
        self.assertEqual(s.heartbeat_msg()["claw"], "open")   # never started moving

    def test_args(self):
        from skillserver.contract import Reject
        spec = self.srv.specs["claw"]
        self.assertEqual(spec.validate({"action": "open"}), {"action": "open"})
        for bad in ({}, {"action": "squeeze"}, {"action": "open", "speed": 1}):
            with self.assertRaises(Reject):
                spec.validate(bad)



class TestCloseBeforeWalking(unittest.TestCase):
    """Walking tools close the claw first (open, it touches the ground)."""

    def run_it(self, pwm_us, interrupt=False):
        pwm = FakePwm()
        pwm.us = pwm_us
        sent = []

        def set_us(us):
            if interrupt and len(sent) > 5:
                raise KeyboardInterrupt
            sent.append(us)
            pwm.us = us
        pwm.set_us = set_us
        with fast(), mock.patch.object(claw_mod, "open_claw", lambda c, dry_run: Claw(CFG, pwm)), \
                mock.patch("builtins.print"):
            ok = claw_mod.close_before_walking({"claw": CFG})
        return ok, pwm.us, sent

    def test_open_claw_gets_closed(self):
        ok, us, sent = self.run_it(2000)
        self.assertTrue(ok)
        self.assertEqual(us, 1000)
        self.assertGreater(len(sent), 10)       # ramped, not jumped

    def test_unknown_jumps_closed_and_closed_is_left_alone(self):
        self.assertEqual(self.run_it(None)[1], 1000)
        ok, us, sent = self.run_it(1000)
        self.assertEqual((ok, us, sent), (True, 1000, []))

    def test_ctrl_c_holds_and_cancels_the_walk(self):
        ok, us, _ = self.run_it(2000, interrupt=True)
        self.assertFalse(ok)
        self.assertTrue(1000 < us < 2000)

    def test_no_claw_still_walks(self):
        with mock.patch.object(claw_mod, "open_claw", lambda c, dry_run: None), \
                mock.patch("builtins.print"):
            self.assertTrue(claw_mod.close_before_walking({}))


if __name__ == "__main__":
    unittest.main()
