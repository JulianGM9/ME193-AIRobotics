"""Plot the planned joint angles of a walking run. No hardware needed.

    python -m tools.plot_gait                      # current robot.yaml gait settings
    python -m tools.plot_gait --stride 120 --direction 90 --cycles 2

Writes plots/gait_plan.html: an interactive chart (hover for exact values) of
every joint over time for: stagger feet -> N cycles -> feet home. Angles are the
commanded plan, with the same clamping and move timing the robot uses.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pentapod.motion as motion_mod
from pentapod import config
from pentapod.gait import GaitParams, WaveGait
from pentapod.lx16a import BROADCAST_ID
from pentapod.motion import Robot

OUT = config.ROOT / "plots" / "gait_plan.html"
TEMPLATE = Path(__file__).with_name("gait_plot_template.html")


class SimBus:
    """Stands in for the servo bus: servos reach each target exactly."""

    def __init__(self):
        self.staged, self.pos = {}, {}

    def read_position(self, sid):
        return self.pos[sid]

    def move_prepare(self, sid, p, ms):
        self.staged[sid] = p

    def start_moves(self, sid=BROADCAST_ID):
        self.pos.update(self.staged)
        self.staged = {}

    def close(self):
        pass


def simulate(cfg: dict, params: GaitParams, cycles: int) -> dict:
    bus = SimBus()
    robot = Robot(cfg, bus=bus)
    gait = WaveGait(robot, params)
    clock = [0.0]

    def angles() -> dict[str, float]:
        out = {}
        for (leg, name), j in robot.joints.items():
            v = j.to_deg(bus.pos[j.sid]) if j.enabled else params.stand_lift_deg
            if name == "swing":
                v -= robot.swing_rest[leg]
            out[f"{leg}{name[0]}"] = round(v, 2)
        return out

    # Start standing exactly at the stand pose.
    stand = robot.named_pose("stand")
    for key, j in robot.joints.items():
        if j.enabled:
            bus.pos[j.sid] = j.to_pos(stand[key])[0]
            robot.commanded[j.sid] = bus.pos[j.sid]

    points = [{"t": 0.0, **angles()}]
    moves = []

    def run(states, segment):
        for st in states:
            t0 = clock[0]
            dur = robot.move(gait.targets(st), ms=params.phase_ms)
            clock[0] += dur / 1000
            end = angles()
            points.append({"t": round(clock[0], 3), **end})
            clock[0] += 0.1  # move_wait settle time
            points.append({"t": round(clock[0], 3), **end})
            gait.state = st
            moves.append({"t0": round(t0, 3), "t1": round(clock[0], 3), "label": st.label,
                          "lifted": st.lifted, "seg": segment,
                          "margin": round(gait.margin(st)), "end": end})

    run(gait.plan_to(gait.start_offsets(), "stagger"), "Stagger feet")
    for c in range(cycles):
        run(gait.plan_cycle(gait.state.offsets),
            "Walking cycle" if cycles == 1 else f"Cycle {c + 1}")
    run(gait.plan_to({l: 0.0 for l in robot.legs}, "home"), "Feet home")

    # Air/slide intervals per leg step, for the timeline strip.
    steps = []
    for m in moves:
        words = m["label"].split()
        if words[0] != "leg":
            continue
        leg, what = int(words[1]), words[2]
        if what in ("up", "slide"):
            steps.append({"leg": leg, "t0": m["t0"], "t1": m["t1"],
                          "kind": "slide" if what == "slide" else "step"})
        else:
            steps[-1]["t1"] = m["t1"]

    return {
        "params": {"stride": params.stride_mm, "heading": params.direction_deg,
                   "height": params.step_height_deg, "phase_ms": params.phase_ms,
                   "order": params.leg_order, "stand_lift": params.stand_lift_deg,
                   "rest": robot.swing_rest[1], "braced": sorted(robot.braced),
                   "speed": robot.max_speed_dps, "cycles": cycles},
        "points": points, "moves": moves, "steps": steps,
    }


def main() -> int:
    cfg = config.load()
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cycles", type=int, default=1)
    ap.add_argument("--direction", type=float, dest="direction_deg")
    ap.add_argument("--stride", type=float, dest="stride_mm")
    ap.add_argument("--height", type=float, dest="step_height_deg")
    ap.add_argument("--phase-ms", type=int, dest="phase_ms")
    ap.add_argument("--order")
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args()
    order = [int(x) for x in a.order.split(",")] if a.order else None
    params = GaitParams.from_cfg(cfg, direction_deg=a.direction_deg, stride_mm=a.stride_mm,
                                 step_height_deg=a.step_height_deg, phase_ms=a.phase_ms,
                                 leg_order=order)
    motion_mod.time.sleep = lambda s: None  # simulation: no real waiting
    data = simulate(cfg, params, a.cycles)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(TEMPLATE.read_text().replace("__GAIT_DATA__", json.dumps(data)))
    total = data["moves"][-1]["t1"]
    print(f"Wrote {out}  ({len(data['moves'])} moves, {total:.1f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
