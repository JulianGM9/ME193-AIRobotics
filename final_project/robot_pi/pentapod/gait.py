"""Wave gait: one foot in the air at a time, body shifted in small increments.

Model
-----
Each leg has a stride offset p in [-0.5, +0.5]: how far its foot sits from its
rest spot along the walking direction, as a fraction of the stride.

  step   (leg in the air): lift, move foot to p = +0.5, lower
  shift  (all feet down):  every foot moves back by 1/N stride -> body moves forward

Legs are staggered so the next leg to step is always at p = -0.5. After N steps
and N shifts every leg is back where it started and the body has moved one stride.

Each leg has only 2 joints, so at a fixed body height a planted foot can only
move along an arc around its shoulder. The foot is aimed at its target (the swing
angle points at it); any in/out (radial) difference can't be produced and shows
up as a little foot slip. Small strides keep that small.

Legs that can't lift but are braced (see robot.yaml legs.braced) slide their
foot forward on their turn instead of stepping.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from pentapod.motion import Key, Robot


@dataclass
class GaitParams:
    direction_deg: float = 0.0
    stride_mm: float = 30.0
    step_height_deg: float = 20.0
    stand_lift_deg: float = -25.0
    phase_ms: int = 600
    leg_order: list[int] = field(default_factory=lambda: [1, 2, 3, 4, 5])
    min_margin_mm: float = 30.0
    com_offset_mm: tuple[float, float] = (0.0, 0.0)

    @classmethod
    def from_cfg(cls, cfg: dict, **overrides) -> "GaitParams":
        g = dict(cfg.get("gait", {}))
        g["stand_lift_deg"] = cfg["poses"]["stand"]["lift"]
        g.update({k: v for k, v in overrides.items() if v is not None})
        g["com_offset_mm"] = tuple(g.get("com_offset_mm", (0, 0)))
        g["leg_order"] = [int(x) for x in g["leg_order"]]
        known = cls.__dataclass_fields__
        return cls(**{k: v for k, v in g.items() if k in known})


@dataclass
class State:
    offsets: dict[int, float]   # leg -> stride fraction p
    lifted: int | None          # leg in the air, if any
    label: str


class GaitError(Exception):
    pass


class WaveGait:
    def __init__(self, robot: Robot, params: GaitParams):
        self.r, self.p = robot, params
        if sorted(params.leg_order) != robot.legs:
            raise GaitError(f"leg_order {params.leg_order} must list each of {robot.legs} once")
        for leg in robot.legs:
            if not robot.can_support(leg):
                raise GaitError(f"leg {leg} can neither lift nor support weight. "
                                "Brace it and add it to legs.braced in robot.yaml.")
        self.n = len(params.leg_order)
        self.state = State({l: 0.0 for l in robot.legs}, None, "stand")

    # ---- kinematics -----------------------------------------------------------
    def swing_for(self, leg: int, p: float) -> float:
        """Swing angle (deg from radial) that aims the foot at offset p."""
        rest = self.r.swing_rest[leg]
        x0, y0 = self.r.foot_xy(leg, rest, self.p.stand_lift_deg)
        d = math.radians(self.p.direction_deg)
        s = p * self.p.stride_mm
        sx, sy = self.r.shoulder_xy(leg)
        ang = math.degrees(math.atan2(y0 + s * math.sin(d) - sy, x0 + s * math.cos(d) - sx))
        return (ang - self.r.leg_angle[leg] + 180) % 360 - 180

    def targets(self, st: State) -> dict[Key, float]:
        t = {}
        for leg in self.r.legs:
            t[(leg, "swing")] = self.swing_for(leg, st.offsets[leg])
            lift = self.p.stand_lift_deg
            if leg == st.lifted:
                lift += self.p.step_height_deg
            t[(leg, "lift")] = lift
        return t

    def margin(self, st: State) -> float:
        support = [l for l in self.r.legs if l != st.lifted and self.r.can_support(l)]
        return self.r.stability_margin_mm(self.targets(st), support, self.p.com_offset_mm)

    # ---- planning -------------------------------------------------------------
    def _step(self, offsets: dict[int, float], leg: int, new_p: float) -> list[State]:
        before = dict(offsets)
        offsets[leg] = new_p
        after = dict(offsets)
        if self.r.can_lift(leg):
            return [State(before, leg, f"leg {leg} up"),
                    State(after, leg, f"leg {leg} forward"),
                    State(after, None, f"leg {leg} down")]
        return [State(after, None, f"leg {leg} slide (braced, can't lift)")]

    def start_offsets(self) -> dict[int, float]:
        return {leg: -0.5 + k / self.n for k, leg in enumerate(self.p.leg_order)}

    def plan_to(self, goal: dict[int, float], why: str) -> list[State]:
        """Step each leg (one at a time) from the current offsets to `goal`."""
        offsets = dict(self.state.offsets)
        states = []
        if self.state.lifted is not None:  # e.g. after a freeze mid-step
            states.append(State(dict(offsets), None, f"leg {self.state.lifted} down ({why})"))
        for leg in self.p.leg_order:
            if abs(offsets[leg] - goal[leg]) > 1e-6:
                states += self._step(offsets, leg, goal[leg])
        return states

    def plan_cycle(self, offsets: dict[int, float]) -> list[State]:
        offsets = dict(offsets)
        states = []
        for leg in self.p.leg_order:
            states += self._step(offsets, leg, 0.5)
            for l in offsets:
                offsets[l] -= 1.0 / self.n
            states.append(State(dict(offsets), None, "body shift"))
        return states

    def check(self, states: list[State]) -> tuple[float, State | None]:
        """Lowest balance margin over a plan, and the first unsafe state (if any)."""
        worst, bad = math.inf, None
        for st in states:
            m = self.margin(st)
            worst = min(worst, m)
            if m < self.p.min_margin_mm and bad is None:
                bad = st
        return worst, bad

    def check_swing_limits(self, states: list[State]) -> list[str]:
        """Joints that the plan would push into their calibrated limits."""
        msgs = set()
        for st in states:
            for key, deg in self.targets(st).items():
                j = self.r.joints[key]
                lo, hi = j.deg_range
                if j.enabled and not lo <= deg <= hi:
                    msgs.add(f"leg {key[0]} {key[1]} needs {deg:.1f} deg, range {lo:.1f}..{hi:.1f}")
        return sorted(msgs)

    # ---- execution ------------------------------------------------------------
    def execute(self, states: list[State], on_state=None) -> None:
        """Run states in order. Raises GaitError on an unsafe state or bad health.

        KeyboardInterrupt propagates to the caller (which should freeze).
        self.state always reflects the last state fully reached.
        """
        for st in states:
            m = self.margin(st)
            if m < self.p.min_margin_mm:
                raise GaitError(f"'{st.label}' would leave only {m:.0f} mm balance margin")
            self.r.move_wait(self.targets(st), ms=self.p.phase_ms)
            self.state = State(dict(st.offsets), st.lifted, st.label)
            if on_state:
                on_state(st, m)
