"""Phase 5: walk with the wave gait.

    python -m tools.walk --dry-run                 # plan + balance check only, no motion
    python -m tools.walk --cycles 2                # walk toward leg 1
    python -m tools.walk --cycles 3 --direction 90 --stride 40 --height 15
    python -m tools.walk --cycles 0                # walk until Ctrl+C (then [r] = feet home)

Sequence: stand -> stagger the feet one at a time -> N cycles -> step every
foot back home one at a time -> stand.  Defaults come from robot.yaml (gait:).

Ctrl+C = FREEZE (servos hold, no drop). You then choose: return home safely,
hold, or go limp.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time

from pentapod import config
from pentapod.gait import GaitError, GaitParams, WaveGait
from pentapod.motion import Robot
from skillserver.claw import close_before_walking


def main() -> int:
    cfg = config.load()
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cycles", type=int, default=1, help="0 = keep walking until Ctrl+C")
    ap.add_argument("--direction", type=float, dest="direction_deg",
                    help="heading, deg CCW from leg 1")
    ap.add_argument("--stride", type=float, dest="stride_mm", help="mm per cycle")
    ap.add_argument("--height", type=float, dest="step_height_deg", help="thigh raise, deg")
    ap.add_argument("--phase-ms", type=int, dest="phase_ms", help="ms per sub-move")
    ap.add_argument("--order", help="leg order, e.g. 1,3,5,2,4")
    ap.add_argument("--dry-run", action="store_true", help="plan and check only")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="  ! %(message)s")

    order = [int(x) for x in a.order.split(",")] if a.order else None
    params = GaitParams.from_cfg(cfg, direction_deg=a.direction_deg, stride_mm=a.stride_mm,
                                 step_height_deg=a.step_height_deg, phase_ms=a.phase_ms,
                                 leg_order=order)

    class NoBus:  # dry run never opens the serial port
        def close(self): pass

    robot = Robot(cfg, bus=NoBus() if a.dry_run else None)
    try:
        gait = WaveGait(robot, params)
    except GaitError as e:
        print(f"Can't build the gait: {e}")
        return 1

    start = gait.plan_to(gait.start_offsets(), "stagger")
    cycle = gait.plan_cycle(gait.start_offsets())
    worst, bad = gait.check(start + cycle)
    limits = gait.check_swing_limits(start + cycle)

    print(f"Wave gait: heading {params.direction_deg:.0f} deg, stride {params.stride_mm:.0f} mm, "
          f"step height {params.step_height_deg:.0f} deg, {params.phase_ms} ms per move, "
          f"order {params.leg_order}")
    braced = sorted(robot.braced)
    if braced:
        print(f"Braced legs (slide instead of stepping): {braced}")
    print(f"Moves per cycle: {len(cycle)}; lowest balance margin: {worst:.0f} mm "
          f"(minimum allowed {params.min_margin_mm:.0f})")
    for leg in params.leg_order:
        st = next((s for s in cycle if s.lifted == leg), None)
        if st:
            print(f"  leg {leg} in the air: margin {gait.margin(st):.0f} mm")
    if limits:
        print("Joint limits would clamp (the foot won't reach its target):")
        for m in limits:
            print("  " + m)
    if bad:
        print(f"REFUSING: '{bad.label}' would leave only {gait.margin(bad):.0f} mm margin.")
        return 1
    if a.dry_run:
        print("Dry run only; nothing moved.")
        return 0

    if a.cycles < 0:
        print("--cycles must be 0 (until Ctrl+C) or more")
        robot.close()
        return 1
    forever = a.cycles == 0
    if forever:
        print("\nThe robot will close the claw, stand, stagger its feet, then WALK UNTIL YOU PRESS Ctrl+C.")
        print("Ctrl+C freezes it; then choose [r] to bring the feet home and stand.")
    else:
        print("\nThe robot will close the claw, stand, stagger its feet, walk, then bring its feet home.")
    print("Ctrl+C at any time = FREEZE (holds position).")
    if input("Clear area, robot ready? [y/N] ").strip().lower() != "y":
        robot.close()
        return 0
    if not close_before_walking(cfg):
        robot.close()
        return 1

    def show(st, m):
        print(f"  {st.label:<38} margin {m:4.0f} mm")

    try:
        try:
            h = robot.health()
            if h.critical:
                print("Health problem, not starting: " + "; ".join(h.warnings))
                return 1
            print("Standing up ...")
            robot.move_wait(robot.named_pose("stand"))
            print("Staggering feet ...")
            gait.execute(start, show)
            c = 0
            t_walk = time.monotonic()
            while forever or c < a.cycles:
                c += 1
                mins = (time.monotonic() - t_walk) / 60
                print(f"Cycle {c}" + ("" if forever else f"/{a.cycles}") +
                      f"  (planned distance so far {(c - 1) * params.stride_mm:.0f} mm, "
                      f"{mins:.1f} min)")
                gait.execute(gait.plan_cycle(gait.state.offsets), show)
                h = robot.health()
                print(f"  supply {h.min_vin_mv / 1000:.2f} V, hottest {h.max_temp_c} C")
                for w in h.warnings:
                    print("  ! " + w)
                if h.critical:
                    raise GaitError("critical health warning")
            print("Bringing feet home ...")
            gait.execute(gait.plan_to({l: 0.0 for l in robot.legs}, "home"), show)
            print("Done. Robot is standing.")
            return 0
        except (KeyboardInterrupt, GaitError) as e:
            robot.freeze()
            print(f"\nFROZEN ({'Ctrl+C' if isinstance(e, KeyboardInterrupt) else e}). "
                  "Servos are holding.")
            return recover(robot, gait)
    finally:
        robot.close()


def recover(robot: Robot, gait: WaveGait) -> int:
    while True:
        try:
            c = input("  [r] return feet home and stand   [h] hold and exit   "
                      "[l] limp (only if on the stand)  > ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            c = "h"
        if c == "h":
            print("Holding. Exiting.")
            return 1
        if c == "l":
            robot.limp()
            print("All limp.")
            return 1
        if c == "r":
            try:
                time.sleep(0.2)
                gait.execute(gait.plan_to({l: 0.0 for l in robot.legs}, "recover"),
                             lambda st, m: print(f"  {st.label:<38} margin {m:4.0f} mm"))
                print("Feet home, standing.")
                return 1
            except (KeyboardInterrupt, GaitError) as e:
                robot.freeze()
                print(f"\nFROZEN again ({e or 'Ctrl+C'}).")


if __name__ == "__main__":
    sys.exit(main())
