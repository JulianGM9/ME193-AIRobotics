"""Offline tests for live driving (simulated servos and claw, real time).

    python -m unittest tests.test_drive
"""
import time
import unittest

from pentapod import config
from pentapod.drive import Drive
from pentapod.gait import GaitError
from pentapod.motion import Robot
from pentapod.trot import trot_params
from skillserver.claw import open_claw
from skillserver.fakebus import FakeBus
from tools.drive import handle, headings, parse_keys


class TestKeys(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_keys("\x1b[A\x1bOBW \x1b[C\x1b[D\x1b[3~"),
                         ["w", "s", "w", " ", "d", "a"])


class TestDrive(unittest.TestCase):
    def setUp(self):
        self.d = None

    def tearDown(self):
        if self.d and self.d.alive():
            self.d.freeze()
            self.d.quit()
            self.d.join(3)

    def make(self, start=True, **kw):
        cfg = config.load()
        self.bus = FakeBus(config.load_servos())
        self.r = Robot(cfg, bus=self.bus)
        self.said = []
        self.claw = open_claw(cfg["claw"], dry_run=True)
        self.d = Drive(self.r, trot_params(cfg, phase_ms=300, **kw), 90, self.claw,
                       {"open_claw": True, "legs_to": "stand"}, hold_s=0.3, say=self.said.append)
        if start:
            self.d.start()
            self.wait("standing")
        return self.d

    def wait(self, state, timeout=15):
        end = time.monotonic() + timeout
        while self.d.state != state:
            self.assertLess(time.monotonic(), end, f"still {self.d.state}: {self.said}")
            time.sleep(0.005)

    def hold(self, heading, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.d.drive(heading)
            time.sleep(0.03)

    def assert_standing(self):
        time.sleep(0.1)
        for key, want in self.r.named_pose("stand").items():
            self.assertAlmostEqual(self.r.read_angles()[key], want, delta=0.5)

    def test_keys_map_to_directions(self):
        d = self.make(start=False)
        got = {k: d.snap(h) for k, h in headings(self.r).items()}
        self.assertEqual(got, {"w": (1, 1), "s": (1, -1), "a": (2, 1), "d": (5, 1),
                               "1": (1, 1), "2": (2, 1), "3": (3, 1), "4": (4, 1), "5": (5, 1)})

    def test_reverse_pushes_the_other_way(self):
        d = self.make(start=False)
        for sign in (1, -1):
            g = d._make_gait(1, sign)
            leg = g.pair_b[0]                      # planted during the first step
            t = g.smooth_steps(1, 90)[0]["ticks"][-1][1]
            before = self.r.foot_xy(leg, self.r.swing_rest[leg], -35)[0]
            after = self.r.foot_xy(leg, t[(leg, "swing")], -35)[0]
            self.assertLess((after - before) * sign, 0)  # feet go back = body goes forward

    def test_hold_walks_and_release_stands(self):
        self.make()
        self.hold(0, 3.5)                          # includes closing the claw
        self.assertEqual(self.claw.state, "closed")
        self.assertEqual(self.d.state, "walking")
        self.wait("standing")
        self.assert_standing()

    def test_change_direction_goes_home_first(self):
        self.make()
        self.claw.move_to(0, lambda: None)
        self.hold(0, 1.5)
        self.hold(180, 3.0)
        self.assertEqual(self.d.way, (1, -1))
        self.hold(72, 3.0)
        self.assertEqual(self.d.way, (2, 1))
        self.wait("standing")
        self.assert_standing()
        self.assertNotIn("FROZEN", " ".join(self.said))

    def test_freeze_is_fast_latched_and_recoverable(self):
        self.make()
        self.claw.move_to(0, lambda: None)
        self.hold(0, 1.0)
        self.assertEqual(self.d.state, "walking")
        t = time.monotonic()
        handle(self.d, headings(self.r), ["w", " ", "w"])
        self.wait("frozen")
        self.assertLess(time.monotonic() - t, 0.15)
        before = self.r.read_angles()
        self.hold(0, 0.5)                          # driving keys do nothing now
        self.assertEqual((self.d.state, self.r.read_angles()), ("frozen", before))
        self.d.reset()
        self.wait("standing")
        self.assert_standing()

    def test_claw_request_stops_walking(self):
        self.make()
        self.claw.move_to(0, lambda: None)
        self.hold(0, 1.0)
        self.d.claw(True)
        self.wait("claw")
        self.assertTrue(self.d._home())
        self.wait("standing")
        self.assertEqual(self.claw.state, "open")

    def test_quit_stands_and_opens_claw(self):
        self.make()
        self.claw.move_to(0, lambda: None)
        self.hold(0, 1.0)
        self.d.quit()
        self.d.join(15)
        self.assertEqual((self.d.state, self.claw.state), ("off", "open"))
        self.assert_standing()

    def test_low_voltage_freezes(self):
        self.make()
        self.claw.move_to(0, lambda: None)
        self.hold(0, 0.8)
        self.bus.vin_mv = 5900
        self.wait("frozen")
        self.assertIn("critically low", self.d.reason)

    def test_bad_stride_refused_up_front(self):
        with self.assertRaises(GaitError):
            self.make(start=False, stride_mm=400)


if __name__ == "__main__":
    unittest.main()
