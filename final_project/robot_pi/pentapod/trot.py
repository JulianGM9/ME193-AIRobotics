"""Balance-leg trot: walk toward one leg using the other four in diagonal pairs.

The leg pointing in the walking direction is the BALANCE leg. It stays planted
at its rest angle the whole time and skids along the floor as the body moves.
The other four legs walk in diagonal pairs, like a trotting quadruped:

    toward leg 1:   pair A = legs 2 + 4   (front-left  + rear-right)
                    pair B = legs 5 + 3   (front-right + rear-left)

One STEP (pair A shown; the next step swaps the pairs):

    1. pair A up
    2. pair A swings forward to +1/2 stride while pair B sweeps back to -1/2:
       the body moves forward one stride
    3. pair A down

There are always three feet down (balance leg + one pair), and the body's
centre stays inside that triangle, so the robot is statically stable at every
moment. A plain 4-leg trot has only two feet down and would need dynamic
balance.

Why the balance leg skids instead of stepping: each leg has only swing + lift,
so at a fixed height its foot moves on a circle around the shoulder. A foot can
rotate sideways but cannot reach further out along its own leg. The balance leg
points along the heading, so the only way it can follow the body is by
sliding. (Aiming it 80 mm forward moves the real foot about 20 mm.)

Offsets: each leg has a stride fraction p, as in gait.py (p * stride_mm along
the heading from the foot's rest spot). The balance leg always has p = 0.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from pentapod.gait import GaitError, GaitParams, WaveGait
from pentapod.motion import Key, Robot


@dataclass
class TrotState:
    offsets: dict[int, float]    # leg -> stride fraction p
    lifted: frozenset[int]       # legs in the air
    label: str


class TrotGait:
    def __init__(self, robot: Robot, params: GaitParams, toward_leg: int):
        legs = robot.legs
        if len(legs) != 5:
            raise GaitError(f"the balance-leg trot needs 5 legs, robot has {legs}")
        if toward_leg not in legs:
            raise GaitError(f"toward_leg must be one of {legs}, got {toward_leg}")
        i = legs.index(toward_leg)
        rel = lambda n: legs[(i + n) % 5]  # noqa: E731  (counter-clockwise neighbours)
        self.r = robot
        self.toward = toward_leg
        self.balance = toward_leg
        self.pair_a = (rel(1), rel(3))     # front-left + rear-right
        self.pair_b = (rel(4), rel(2))     # front-right + rear-left
        self.walkers = self.pair_a + self.pair_b
        self.groups = (self.pair_a, self.pair_b)    # the order they step in
        for leg in self.walkers:
            if not robot.can_lift(leg):
                raise GaitError(f"walking leg {leg} can't lift (servo disabled)")
        if not robot.can_support(self.balance):
            raise GaitError(f"balance leg {self.balance} can't carry weight")
        self.p = replace(params, direction_deg=float(robot.leg_angle[toward_leg]))
        # Reuse the wave gait's foot-aiming kinematics; it is never executed.
        self._aim = WaveGait(robot, self.p)
        self.state = TrotState({l: 0.0 for l in legs}, frozenset(), "stand")
        self.next_pair = self.pair_a

    # ---- kinematics / balance -------------------------------------------------
    def targets(self, st: TrotState) -> dict[Key, float]:
        t = {}
        for leg in self.r.legs:
            t[(leg, "swing")] = self._aim.swing_for(leg, st.offsets[leg])
            lift = self.p.stand_lift_deg
            if leg in st.lifted:
                lift += self.p.step_height_deg
            t[(leg, "lift")] = lift
        return t

    def margin(self, st: TrotState) -> float:
        support = [l for l in self.r.legs if l not in st.lifted]
        return self.r.stability_margin_mm(self.targets(st), support, self.p.com_offset_mm)

    # ---- planning ---------------------------------------------------------------
    @staticmethod
    def _name(pair) -> str:
        return "+".join(map(str, pair))

    def plan_steps(self, n: int) -> list[TrotState]:
        """n steps from the current state, alternating pairs."""
        offsets = dict(self.state.offsets)
        states = self._lower_if_lifted(offsets)
        up = self.next_pair
        for _ in range(n):
            down = self.pair_b if up == self.pair_a else self.pair_a
            u, d = self._name(up), self._name(down)
            states.append(TrotState(dict(offsets), frozenset(up), f"legs {u} up"))
            for l in up:
                offsets[l] = 0.5
            for l in down:
                offsets[l] = -0.5
            states.append(TrotState(dict(offsets), frozenset(up),
                                    f"legs {u} forward, {d} push"))
            states.append(TrotState(dict(offsets), frozenset(), f"legs {u} down"))
            up = down
        return states

    def plan_home(self) -> list[TrotState]:
        """Bring every foot back to its stand spot, one pair at a time. The body
        does not move. Works from any state, including a freeze mid-step."""
        offsets = dict(self.state.offsets)
        states = self._lower_if_lifted(offsets)
        for pair in self.groups:
            if all(abs(offsets[l]) < 1e-6 for l in pair):
                continue
            n = self._name(pair)
            states.append(TrotState(dict(offsets), frozenset(pair), f"legs {n} up (home)"))
            for l in pair:
                offsets[l] = 0.0
            states.append(TrotState(dict(offsets), frozenset(pair), f"legs {n} to stand spot"))
            states.append(TrotState(dict(offsets), frozenset(), f"legs {n} down (home)"))
        return states

    def _lower_if_lifted(self, offsets: dict[int, float]) -> list[TrotState]:
        if self.state.lifted:
            return [TrotState(dict(offsets), frozenset(), "lower lifted legs")]
        return []

    # ---- smooth (streamed) motion ------------------------------------------------------
    # A segment moves every foot from offsets p0 to p1 in one continuous motion,
    # sampled every TICK_MS:
    #   lifted legs:  p eased  p0 -> p1  (cosine: starts and ends gently)
    #                 thigh    stand + h * sin(pi * phase)   (one smooth arc)
    #   planted legs: p linear p0 -> p1  (constant speed: the body glides), or
    #                 eased on the last step so the body comes to rest gently.
    # Consecutive steps join up: the planted pair becomes the lifted pair while
    # its feet are at -1/2 stride, so walking never stops between steps.
    TICK_MS = 40

    def _tick_state(self, p0, p1, lifted, phi, ease_planted):
        e = (1 - math.cos(math.pi * phi)) / 2
        lin = e if ease_planted else phi
        offs = {l: p0[l] + (p1[l] - p0[l]) * (e if l in lifted else lin) for l in p0}
        t = self.targets(TrotState(offs, frozenset(), ""))
        for l in lifted:
            t[(l, "lift")] = self.p.stand_lift_deg + self.p.step_height_deg * math.sin(math.pi * phi)
        return offs, t

    def smooth_segment(self, p1: dict[int, float], lifted, label: str, speed_dps: float,
                       ease_planted: bool = False) -> dict:
        """Plan one smooth segment from the current state to offsets p1.

        Returns {"label", "ticks": [(offsets, targets), ...], "ms", "lifted", "p1"}.
        The duration is the shortest whole number of ticks that keeps every joint
        at or under `speed_dps` (checked on the actual sampled points), and never
        shorter than phase_ms.
        """
        p0 = dict(self.state.offsets)
        lifted = frozenset(lifted)
        n = max(2, math.ceil(self.p.phase_ms / self.TICK_MS))
        while True:
            ticks = [self._tick_state(p0, p1, lifted, k / n, ease_planted)
                     for k in range(1, n + 1)]
            prev = self.targets(TrotState(p0, frozenset(), ""))
            worst = 0.0
            for _, t in ticks:
                worst = max(worst, max(abs(t[k] - prev[k]) for k in t))
                prev = t
            rate = worst * 1000 / self.TICK_MS
            if rate <= speed_dps or n > 2000:
                break
            n = math.ceil(n * rate / speed_dps) + 1
        return {"label": label, "ticks": ticks, "ms": n * self.TICK_MS,
                "lifted": lifted, "p1": dict(p1)}

    def smooth_steps(self, n: int, speed_dps: float, last_eases: bool = True) -> list[dict]:
        """n smooth steps from the current state (which must have no legs lifted).
        Each step's planned state is applied as it is planned, so call this once
        per execution chunk, from the robot's actual state."""
        if self.state.lifted:
            raise GaitError("lower the lifted legs before smooth stepping")
        saved = self.state, self.next_pair
        segs = []
        up = self.next_pair
        for i in range(n):
            down = self.pair_b if up == self.pair_a else self.pair_a
            p1 = dict(self.state.offsets)
            p1.update({l: 0.5 for l in up})
            p1.update({l: -0.5 for l in down})
            seg = self.smooth_segment(
                p1, up, f"legs {self._name(up)} step, {self._name(down)} push", speed_dps,
                ease_planted=last_eases and i == n - 1)
            segs.append(seg)
            self.state = TrotState(p1, frozenset(), seg["label"])
            up = down
        self.state, self.next_pair = saved
        return segs

    def smooth_home(self, speed_dps: float) -> list[dict]:
        """Bring each pair's feet back to the stand spot in one smooth arc each.
        Planted legs don't move, so the body doesn't move. After a freeze with
        legs in the air, use plan_home() (speed-capped discrete moves) instead."""
        if self.state.lifted:
            raise GaitError("legs are in the air: use plan_home() to recover")
        saved = self.state, self.next_pair
        segs = []
        for pair in self.groups:
            if all(abs(self.state.offsets[l]) < 1e-6 for l in pair):
                continue
            p1 = dict(self.state.offsets)
            p1.update({l: 0.0 for l in pair})
            seg = self.smooth_segment(p1, pair, f"legs {self._name(pair)} home", speed_dps)
            segs.append(seg)
            self.state = TrotState(p1, frozenset(), seg["label"])
        self.state, self.next_pair = saved
        return segs

    def check_segments(self, segs: list[dict]) -> tuple[float, str | None]:
        """Lowest balance margin over every sampled point, and the first unsafe label."""
        worst, bad = math.inf, None
        for seg in segs:
            for offs, _ in seg["ticks"]:
                m = self.margin(TrotState(offs, seg["lifted"], seg["label"]))
                worst = min(worst, m)
                if m < self.p.min_margin_mm and bad is None:
                    bad = seg["label"]
        return worst, bad

    def run_segment(self, seg: dict, send, between_ticks=None, sleep_until=None) -> None:
        """Stream a segment: send(targets, ms) every TICK_MS on a fixed schedule.

        self.state tracks the last point sent, so a freeze mid-segment can still
        be recovered with plan_home()/smooth_home(). `between_ticks()` runs after
        each point (health / stop checks; may raise).
        """
        import time
        sleep_until = sleep_until or (lambda t: time.sleep(max(0.0, t - time.monotonic())))
        t_next = time.monotonic()
        n = len(seg["ticks"])
        for k, (offs, targets) in enumerate(seg["ticks"], 1):
            send(targets, self.TICK_MS)
            self.state = TrotState(offs, seg["lifted"] if k < n else frozenset(), seg["label"])
            if between_ticks:
                between_ticks()
            t_next += self.TICK_MS / 1000
            sleep_until(t_next)
        self._stepped(seg["lifted"])

    def _stepped(self, lifted: frozenset[int]) -> None:
        for i, g in enumerate(self.groups):
            if lifted == frozenset(g):
                self.next_pair = self.groups[(i + 1) % len(self.groups)]

    # ---- checks -------------------------------------------------------------------
    def check(self, states: list[TrotState]) -> tuple[float, TrotState | None]:
        """Lowest balance margin over a plan, and the first unsafe state (if any)."""
        worst, bad = math.inf, None
        for st in states:
            m = self.margin(st)
            worst = min(worst, m)
            if m < self.p.min_margin_mm and bad is None:
                bad = st
        return worst, bad

    def check_limits(self, states: list[TrotState]) -> list[str]:
        """Joints the plan would push past their calibrated limits."""
        msgs = set()
        for st in states:
            for key, deg in self.targets(st).items():
                j = self.r.joints[key]
                lo, hi = j.deg_range
                if j.enabled and not lo <= deg <= hi:
                    msgs.add(f"leg {key[0]} {key[1]} needs {deg:.1f} deg, "
                             f"range {lo:.1f}..{hi:.1f}")
        return sorted(msgs)

    # ---- execution ----------------------------------------------------------------
    def advance(self, st: TrotState) -> None:
        """Record that `st` was fully reached (call after each completed move)."""
        self.state = st
        self._stepped(st.lifted)

    def execute(self, states: list[TrotState], move_wait, on_state=None,
                between=None) -> None:
        """Run states in order with `move_wait(targets, ms)`.

        `between()` is called after every move (stop / power checks; it may
        raise). Raises GaitError before any move whose balance margin is too low.
        self.state always reflects the last state fully reached.
        """
        for st in states:
            m = self.margin(st)
            if m < self.p.min_margin_mm:
                raise GaitError(f"'{st.label}' would leave only {m:.0f} mm balance margin")
            move_wait(self.targets(st), self.p.phase_ms)
            self.advance(st)
            if on_state:
                on_state(st, m)
            if between:
                between()


class TurnGait(TrotGait):
    """Spin on the spot: every leg swings the same way round.

    Legs step in three groups (two diagonal pairs, then the fifth leg alone). While
    one group is in the air all the others sweep back together, which turns the body.
    Unlike the walking trot no foot has to be dragged: every leg takes its turn.

    Offsets p are fractions of `swing_deg`, as swing angle from the rest angle.
    direction +1 = the body turns left (counter-clockwise from above), -1 = right.
    """

    def __init__(self, robot: Robot, params: GaitParams, direction: int, swing_deg: float):
        super().__init__(robot, params, robot.legs[0])
        if not robot.can_lift(self.balance):
            raise GaitError(f"leg {self.balance} can't lift (servo disabled)")
        self.direction, self.swing_deg = direction, swing_deg
        self.groups = (self.pair_a, self.pair_b, (self.balance,))

    def targets(self, st: TrotState) -> dict[Key, float]:
        t = {}
        for leg in self.r.legs:
            t[(leg, "swing")] = (self.r.swing_rest[leg]
                                 + self.direction * self.swing_deg * st.offsets[leg])
            t[(leg, "lift")] = self.p.stand_lift_deg + (
                self.p.step_height_deg if leg in st.lifted else 0.0)
        return t

    def _next_offsets(self, offsets: dict[int, float], i: int) -> dict[int, float]:
        """Group i steps to the front; all others sweep back by the same amount, so
        they don't fight each other. The amount is 1/2 once going, less at the start:
        no leg may have passed -1/2 when its turn to step comes."""
        n = len(self.groups)
        nxt, last = self.groups[(i + 1) % n], self.groups[(i + 2) % n]
        d = min(0.5, *(offsets[l] + 0.5 for l in nxt), *((offsets[l] + 0.5) / 2 for l in last))
        return {l: 0.5 if l in self.groups[i] else p - d for l, p in offsets.items()}

    def _plan(self, n: int):
        offsets, i = dict(self.state.offsets), self.groups.index(self.next_pair)
        for k in range(n):
            g = (i + k) % len(self.groups)
            new = self._next_offsets(offsets, g)
            yield self.groups[g], offsets, new
            offsets = new

    def plan_steps(self, n: int) -> list[TrotState]:
        states = self._lower_if_lifted(dict(self.state.offsets))
        for legs, p0, p1 in self._plan(n):
            name = self._name(legs)
            states += [TrotState(dict(p0), frozenset(legs), f"legs {name} up"),
                       TrotState(dict(p1), frozenset(legs), f"legs {name} round, others push"),
                       TrotState(dict(p1), frozenset(), f"legs {name} down")]
        return states

    def smooth_steps(self, n: int, speed_dps: float, last_eases: bool = True) -> list[dict]:
        if self.state.lifted:
            raise GaitError("lower the lifted legs before smooth stepping")
        saved, segs = self.state, []
        for k, (legs, _, p1) in enumerate(list(self._plan(n))):
            segs.append(self.smooth_segment(p1, legs, f"legs {self._name(legs)} round",
                                            speed_dps, ease_planted=last_eases and k == n - 1))
            self.state = TrotState(p1, frozenset(), "")
        self.state = saved
        return segs

    def turn_deg(self, seg: dict) -> float:
        """How far the body turns in a segment (+ = left) if the feet grip."""
        a, b = (self.targets(TrotState(p, frozenset(), "")) for p in
                (self.state.offsets, seg["p1"]))
        down = [l for l in self.r.legs if l not in seg["lifted"]]
        p, q = ([self.r.foot_xy(l, t[(l, "swing")], self.p.stand_lift_deg) for l in down]
                for t in (a, b))

        def centred(pts):
            cx, cy = (sum(c) / len(pts) for c in zip(*pts))
            return [(x - cx, y - cy) for x, y in pts]
        p, q = centred(p), centred(q)
        cross = sum(qx * py - qy * px for (px, py), (qx, qy) in zip(p, q))
        dot = sum(qx * px + qy * py for (px, py), (qx, qy) in zip(p, q))
        return math.degrees(math.atan2(cross, dot))


class Watch:
    """Rolling health check: one servo's voltage + temperature per call (~7 ms)."""

    def __init__(self, robot: Robot):
        self.r = robot
        self.sids = [j.sid for j in robot.enabled()]
        self.i = 0
        self.fails = 0
        self.vin: dict[int, int] = {}
        self.temp: dict[int, int] = {}

    def __call__(self) -> None:
        sid = self.sids[self.i % len(self.sids)]
        self.i += 1
        try:
            self.vin[sid] = self.r.bus.read_vin_mv(sid)
            self.temp[sid] = self.r.bus.read_temp_c(sid)
            self.fails = 0
        except Exception:  # noqa: BLE001
            self.fails += 1
            if self.fails >= 10:
                raise GaitError("servo bus stopped answering") from None
            return
        if self.vin[sid] < self.r.vin_crit:
            raise GaitError(f"servo {sid} supply {self.vin[sid] / 1000:.2f} V is critically low")
        if self.temp[sid] >= self.r.temp_crit:
            raise GaitError(f"servo {sid} is at {self.temp[sid]} C")

    def line(self) -> str:
        if not self.vin:
            return "  (no health readings yet)"
        v, t = min(self.vin.values()), max(self.temp.values())
        warn = ("  ! WARM" if t >= self.r.temp_warn else "") + \
               ("  ! LOW VOLTAGE" if v < self.r.vin_warn else "")
        return f"  supply {v / 1000:.2f} V, hottest {t} C{warn}"


def trot_params(cfg: dict, **overrides) -> GaitParams:
    """Gait parameters for the trot: robot.yaml `trot:` over `gait:`, then overrides."""
    base = dict(cfg.get("trot", {}))
    base.update({k: v for k, v in overrides.items() if v is not None})
    return GaitParams.from_cfg(cfg, **base)
