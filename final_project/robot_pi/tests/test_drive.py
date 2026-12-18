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
            g = d._make_gait(1, sign, 40)
            leg = g.pair_b[0]                      # planted during the first step
            t = g.smooth_steps(1, 90)[0]["ticks"][-1][1]
            before = self.r.foot_xy(leg, self.r.swing_rest[leg], g.p.stand_lift_deg)[0]
            after = self.r.foot_xy(leg, t[(leg, "swing")], g.p.stand_lift_deg)[0]
            self.assertLess((after - before) * sign, 0)  # feet go back = body goes forward

    def test_hold_walks_and_release_stands(self):
        self.make()
        self.claw.move_to(self.claw.open_deg, lambda: None)
        self.hold(0, 2)
        self.assertEqual(self.d.state, "walking")
        self.assertEqual(self.claw.state, "open")  # driving never moves the claw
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

    def test_stride_change_while_walking(self):
        self.make()
        self.claw.move_to(0, lambda: None)
        self.hold(0, 1.0)
        slow = self.d.pace
        self.d.set_stride(95)
        with self.assertRaises(GaitError):
            self.d.set_stride(160)                 # too little balance: refused, 95 stays
        self.hold(0, 3.5)
        self.assertEqual((self.d.state, self.d.gait.p.stride_mm), ("walking", 95))
        self.assertGreater(self.d.pace, 2 * slow)
        self.wait("standing")
        self.assert_standing()
        self.assertNotIn("FROZEN", " ".join(self.said))

    def test_app_settings_are_safe_at_every_speed(self):
        d = self.make(start=False)
        for stride in (40, 70, 95):
            d.set_stride(stride)                   # checks balance and limits, all 10 ways
            for leg in [0] + self.r.legs:          # 0 = turning
                for sign in (1, -1):
                    for speed in (30, 45, 60):
                        g = d._make_gait(leg, sign, stride)
                        worst, bad = g.check_segments(g.smooth_steps(7, speed))
                        self.assertIsNone(bad, f"{stride} {leg} {sign} {speed}: {worst:.0f}")

    def test_turn_geometry(self):
        d = self.make(start=False)
        for sign in (1, -1):
            g = d._make_gait(0, sign, 40)
            lifts = {leg: 0 for leg in self.r.legs}
            for _ in range(9):
                seg = g.smooth_steps(1, 60)[0]
                yaw = g.turn_deg(seg)
                self.assertGreater(yaw * sign, 4)          # always turns the asked way
                sweep = {round(seg["p1"][leg] - g.state.offsets[leg], 6)
                         for leg in self.r.legs if leg not in seg["lifted"]}
                self.assertEqual(len(sweep), 1)            # planted legs move as one
                self.assertTrue(all(abs(p) <= 0.5 + 1e-9 for p in seg["p1"].values()))
                for leg in seg["lifted"]:
                    lifts[leg] += 1
                g.run_segment(seg, lambda t, ms: None, sleep_until=lambda t: None)
            self.assertEqual(set(lifts.values()), {3})     # every leg takes its turn
            self.assertAlmostEqual(abs(yaw), 11, delta=1)

    def test_turn_left_moves_planted_feet_clockwise(self):
        d = self.make(start=False)
        for sign in (1, -1):
            g = d._make_gait(0, sign, 40)
            seg = g.smooth_steps(1, 60)[0]
            leg = g.pair_b[0]
            moved = seg["ticks"][-1][1][(leg, "swing")] - self.r.swing_rest[leg]
            self.assertLess(moved * sign, 0)       # + swing = counter-clockwise

    def test_turn_then_walk_then_freeze_while_turning(self):
        self.make()
        self.claw.move_to(0, lambda: None)
        ways = headings(self.r)

        def keys(k, seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                handle(self.d, ways, [k])
                time.sleep(0.03)
        keys("j", 2.5)
        self.assertTrue(self.d.status()["turning"])
        self.assertEqual(self.d.way, (0, 1))
        keys("w", 4)                               # feet go home, then it walks
        self.assertEqual(self.d.way, (1, 1))
        keys("l", 3.5)
        self.assertEqual(self.d.way, (0, -1))
        self.assertNotIn("FROZEN", " ".join(self.said))
        self.d.freeze()
        self.wait("frozen")
        self.d.reset()
        self.wait("standing", 25)
        self.assert_standing()

    def test_height(self):
        self.make()
        top = self.d.status()["height_mm"]

        def keys(k, seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                handle(self.d, headings(self.r), [k])
                time.sleep(0.03)
        self.d.height_mm_s = 40
        keys("k", 0.6)
        self.assertEqual(self.d.state, "height")
        self.d.stop()
        self.wait("standing")
        mid = self.d.status()["height_mm"]
        self.assertTrue(top - 30 < mid < top - 10, (top, mid))
        keys("w", 2)                                # walks at that height
        self.assertEqual(self.d.state, "walking")
        self.assertEqual(self.d.gait.p.stand_lift_deg, self.d.lift)
        keys("k", 6)                                # feet home, then down to the stop
        self.assertEqual(self.d.status()["height_mm"], 285)
        self.assertEqual(self.d.state, "standing")
        self.d.freeze()
        self.wait("frozen")
        self.d.reset()
        self.wait("standing")                       # at the same height, not back up
        time.sleep(0.1)
        self.assertAlmostEqual(self.r.read_angles()[(1, "lift")], self.d.lift, delta=0.5)
        keys("i", 2.5)
        self.assertEqual(self.d.status()["height_mm"], self.d.status()["height_range"][1])
        self.assertNotIn("FROZEN (leg", " ".join(self.said))
        self.assertEqual(" ".join(self.said).count("FROZEN"), 1)

    def test_bad_stride_refused_up_front(self):
        with self.assertRaises(GaitError):
            self.make(start=False, stride_mm=400)


if __name__ == "__main__":
    unittest.main()
