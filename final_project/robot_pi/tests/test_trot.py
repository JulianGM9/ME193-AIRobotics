"""Offline tests for the balance-leg trot (no hardware).

    python -m unittest tests.test_trot
"""
import unittest

from pentapod import config
from pentapod.gait import GaitError
from pentapod.motion import Robot
from pentapod.trot import TrotGait, trot_params


class NoBus:
    def close(self):
        pass


def make(toward, **kw):
    cfg = config.load()
    robot = Robot(cfg, bus=NoBus())
    return robot, TrotGait(robot, trot_params(cfg, **kw), toward)


def run_plan(gait, states):
    for st in states:
        gait.advance(st)


class TestTrot(unittest.TestCase):
    def test_pairs_are_diagonal_for_every_direction(self):
        for k in range(1, 6):
            robot, g = make(k)
            self.assertEqual(g.balance, k)
            self.assertEqual(sorted(g.walkers + (g.balance,)), robot.legs)
            for pair in (g.pair_a, g.pair_b):
                # diagonal = not neighbours of each other on the pentagon
                gap = (pair[1] - pair[0]) % 5
                self.assertIn(gap, (2, 3), f"toward {k}: pair {pair} is not diagonal")
        _, g = make(1)
        self.assertEqual((set(g.pair_a), set(g.pair_b)), ({2, 4}, {3, 5}))

    def test_safe_and_within_limits(self):
        for stride in (None, 40, 80):
            for k in range(1, 6):
                _, g = make(k, stride_mm=stride)
                walk = g.plan_steps(6)
                run_plan(g, walk)
                plan = walk + g.plan_home()
                worst, bad = g.check(plan)
                self.assertIsNone(bad, f"toward {k} stride {stride}: worst {worst:.0f} mm")
                self.assertGreaterEqual(worst, 30)
                self.assertEqual(g.check_limits(plan), [])

    def test_three_feet_down_and_balance_leg_never_lifts(self):
        _, g = make(2)
        for st in g.plan_steps(4):
            self.assertNotIn(g.balance, st.lifted)
            self.assertLessEqual(len(st.lifted), 2)
            self.assertEqual(st.offsets[g.balance], 0.0)

    def test_pairs_alternate_across_calls(self):
        _, g = make(1)
        first = g.plan_steps(1)
        run_plan(g, first)
        second = g.plan_steps(1)
        self.assertEqual(first[0].lifted, frozenset(g.pair_a))
        self.assertEqual(second[0].lifted, frozenset(g.pair_b))

    def test_home_from_anywhere(self):
        _, g = make(4)
        walk = g.plan_steps(3)
        run_plan(g, walk[:4])               # frozen with a pair in the air
        self.assertTrue(g.state.lifted)
        home = g.plan_home()
        self.assertEqual(home[0].lifted, frozenset())   # lowers first
        run_plan(g, home)
        self.assertEqual(g.state.lifted, frozenset())
        self.assertTrue(all(abs(v) < 1e-9 for v in g.state.offsets.values()))
        self.assertEqual(g.plan_home(), [])  # already home: nothing to do

    def test_bad_direction(self):
        with self.assertRaises(GaitError):
            make(6)



class RecBus:
    """Records streamed positions; servos 'reach' each point instantly."""

    def __init__(self, robot_servos):
        self.pos = {}
        self.sent = []

    def read_position(self, sid):
        return self.pos.get(sid, 500)

    def move_prepare(self, sid, p, ms):
        self.pos[sid] = p

    def start_moves(self, sid=254):
        self.sent.append(dict(self.pos))

    def close(self):
        pass


class TestSmooth(unittest.TestCase):
    def run_all(self, toward, speed, stride=80, steps=5):
        cfg = config.load()
        bus = RecBus(None)
        robot = Robot(cfg, bus=bus)
        params = trot_params(cfg, stride_mm=stride, phase_ms=300)
        g = TrotGait(robot, params, toward)
        robot.move(robot.named_pose("stand"))          # sets the commanded baseline
        send = lambda t, ms: robot.stream(t, ms, cap_dps=speed)  # noqa: E731
        segs = []
        for i in range(steps):
            seg = g.smooth_steps(1, speed, last_eases=i == steps - 1)[0]
            segs.append(seg)
            g.run_segment(seg, send, sleep_until=lambda t: None)
        for seg in g.smooth_home(speed):
            segs.append(seg)
            g.run_segment(seg, send, sleep_until=lambda t: None)
        return g, segs

    def test_every_point_within_speed_cap_and_safe(self):
        # robot.stream raises ValueError if any point (including across step
        # boundaries) exceeds the cap, so finishing means the whole walk is OK.
        for speed in (30, 60):
            for k in (1, 3):
                g, segs = self.run_all(k, speed)
                worst, bad = g.check_segments(segs)
                self.assertIsNone(bad)
                self.assertGreaterEqual(worst, 30)

    def test_ends_home_and_pairs_alternate(self):
        g, segs = self.run_all(1, 45, steps=3)
        self.assertEqual(g.state.lifted, frozenset())
        self.assertTrue(all(abs(v) < 1e-9 for v in g.state.offsets.values()))
        lifted = [s["lifted"] for s in segs[:3]]
        self.assertEqual(lifted, [frozenset(g.pair_a), frozenset(g.pair_b), frozenset(g.pair_a)])

    def test_faster_cap_means_shorter_steps(self):
        _, slow = self.run_all(1, 30, steps=2)
        _, fast = self.run_all(1, 60, steps=2)
        self.assertLess(fast[1]["ms"], slow[1]["ms"])

    def test_stream_refuses_a_jump(self):
        cfg = config.load()
        robot = Robot(cfg, bus=RecBus(None))
        robot.move(robot.named_pose("stand"))
        t = robot.named_pose("stand")
        t[(1, "swing")] += 10                           # 10 deg in 40 ms = 250 deg/s
        with self.assertRaises(ValueError):
            robot.stream(t, 40, cap_dps=60)


if __name__ == "__main__":
    unittest.main()
