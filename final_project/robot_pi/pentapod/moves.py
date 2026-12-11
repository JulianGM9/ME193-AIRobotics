"""Small motion sequences shared by tools/pose.py and the skill server.

wave: lift one leg as high as its calibration allows (WAVE_TOP_MARGIN_DEG inside
the lift servo's top limit), shake it side to side around its rest angle, bring
it back to centre and lower it to where it started. From stand the other four
legs hold the body (balance margin checked); from sit the body rests on its belly.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pentapod.motion import Key, Robot

WAVE_TOP_MARGIN_DEG = 3.0    # stay this far inside the lift servo's calibrated top
WAVE_AMPLITUDE_DEG = 20.0    # side-to-side shake, each way from the rest angle


@dataclass
class WavePlan:
    leg: int
    lift_deg: float
    amplitude_deg: float
    margin_mm: float | None                      # None = not standing (no balance check)
    moves: list[tuple[dict[Key, float], str]] = field(default_factory=list)


def plan_wave(robot: Robot, base: dict[Key, float], leg: int, shakes: int,
              standing: bool, min_margin_mm: float = 30.0) -> WavePlan:
    """Moves for a wave from pose `base`. Raises ValueError (nothing moved) if the
    leg can't do it or the robot would be short of balance on the other legs."""
    lj, sj = robot.joints[(leg, "lift")], robot.joints[(leg, "swing")]
    if not (lj.enabled and sj.enabled):
        raise ValueError(f"leg {leg} has a disabled servo")
    up = lj.deg_range[1] - WAVE_TOP_MARGIN_DEG
    if up < base[(leg, "lift")] + 10:
        raise ValueError(f"leg {leg} can't lift much above its current angle")
    rest = base[(leg, "swing")]
    slo, shi = sj.deg_range
    amp = min(WAVE_AMPLITUDE_DEG, rest - slo - 2, shi - rest - 2)
    if amp < 5:
        raise ValueError(f"leg {leg} has no room to shake")
    margin = None
    if standing:
        margin = robot.stability_margin_mm(base, [l for l in robot.legs if l != leg])
        if margin < min_margin_mm:
            raise ValueError(f"only {margin:.0f} mm balance margin on the other legs")

    raised = dict(base)
    raised[(leg, "lift")] = up
    moves = [(raised, f"leg {leg} up")]
    for i in range(shakes):
        for d, way in ((+amp, "counter-clockwise"), (-amp, "clockwise")):
            t = dict(raised)
            t[(leg, "swing")] = rest + d
            moves.append((t, f"shake {i + 1}: {way}"))
    moves += [(raised, "back to centre"), (dict(base), f"leg {leg} down")]
    return WavePlan(leg, up, amp, margin, moves)


def sit_moves(robot: Robot, now: dict[Key, float | None]) -> list[tuple[dict[Key, float], str]]:
    """The two moves of a safe sit from ANY pose (`now` = joint angles read back):
    1) thighs up with the swings left where they are, so the body lowers onto its
       belly and the feet carry no weight; a swing read slightly past its limit
       (e.g. moved by hand while limp) is pulled back inside the calibrated range;
    2) swing every leg to its rest angle (the sit pose)."""
    sit = robot.named_pose("sit")
    thighs_up = {}
    for k, v in sit.items():
        if k[1] == "lift" or now.get(k) is None:
            thighs_up[k] = v
        else:
            lo, hi = robot.joints[k].deg_range
            thighs_up[k] = min(hi, max(lo, now[k]))
    return [(thighs_up, "thighs up (body onto its belly)"), (sit, "legs to rest (sit)")]
