"""Walk toward a leg with the balance-leg trot (pentapod/trot.py).

    python -m tools.trot --dry-run                    # plan + balance check, nothing moves
    python -m tools.trot --dry-run --plot             # ... and write plots/trot_plan.html
    python -m tools.trot --toward 1 --steps 2         # walk 2 steps toward leg 1
    python -m tools.trot --toward 3 --steps 4 --stride 60
    python -m tools.trot --toward 1 --steps 0         # walk until Ctrl+C (then [r] = feet home)
    python -m tools.trot --smooth --steps 0 --stride 80   # smooth, continuous leg motion

--smooth streams a continuous trajectory (a point every 40 ms) instead of
separate up / swing / down moves: the lifted pair follows one sine-shaped arc
and the planted pair sweeps at constant speed, so the body glides. Joint speed
is capped by --speed (default robot.yaml trot.max_speed_dps). Health (voltage,
temperature) is checked continuously, one servo per point.

The leg you walk toward is the balance leg: it stays planted and skids along.
The other four step in diagonal pairs. Sequence: stand -> N steps -> bring each
pair's feet back to the stand spot -> standing. Defaults: robot.yaml `trot:`.

Ctrl+C = FREEZE (servos hold, no drop). You then choose: return feet home,
hold, or go limp.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

from pentapod import config
from pentapod.gait import GaitError
from pentapod.motion import Robot
from skillserver.claw import close_before_walking
from pentapod.trot import TrotGait, TrotState, trot_params

PLOT_OUT = config.ROOT / "plots" / "trot_plan.html"
TEMPLATE = Path(__file__).with_name("gait_plot_template.html")


class NoBus:  # dry run never opens the serial port
    def close(self):
        pass


def describe(gait: TrotGait, steps: int) -> tuple[list[TrotState], list[TrotState], bool]:
    p = gait.p
    walk = gait.plan_steps(steps)
    saved = gait.state, gait.next_pair
    for st in walk:          # plan home from where the walk ends
        gait.advance(st)
    home = gait.plan_home()
    gait.state, gait.next_pair = saved
    worst, bad = gait.check(walk + home)
    limits = gait.check_limits(walk + home)
    print(f"Balance-leg trot toward leg {gait.toward} (heading {p.direction_deg:.0f} deg): "
          f"{steps} step(s) of {p.stride_mm:.0f} mm, step height {p.step_height_deg:.0f} deg, "
          f"{p.phase_ms} ms min per move")
    print(f"  balance leg {gait.balance} (skids)   pair A = legs {gait._name(gait.pair_a)}   "
          f"pair B = legs {gait._name(gait.pair_b)}")
    print(f"  moves: {len(walk)} walking + {len(home)} to bring feet home; "
          f"lowest balance margin {worst:.0f} mm (minimum {p.min_margin_mm:.0f})")
    for pair in (gait.pair_a, gait.pair_b):
        st = next((s for s in walk if s.lifted == frozenset(pair) and "forward" in s.label), None)
        if st:
            print(f"  legs {gait._name(pair)} in the air: margin {gait.margin(st):.0f} mm")
    ok = True
    if limits:
        print("REFUSING: joints would hit their calibrated limits:")
        for m in limits:
            print("  " + m)
        ok = False
    if bad:
        print(f"REFUSING: '{bad.label}' would leave only {gait.margin(bad):.0f} mm margin.")
        ok = False
    return walk, home, ok


def main() -> int:
    cfg = config.load()
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--toward", type=int, default=1, help="leg to walk toward (1-5)")
    ap.add_argument("--steps", type=int, default=2, help="0 = keep walking until Ctrl+C")
    ap.add_argument("--stride", type=float, dest="stride_mm", help="mm per step")
    ap.add_argument("--height", type=float, dest="step_height_deg", help="thigh raise, deg")
    ap.add_argument("--phase-ms", type=int, dest="phase_ms", help="min ms per move")
    ap.add_argument("--smooth", action="store_true", help="continuous sine-arc motion")
    ap.add_argument("--speed", type=float,
                    help="smooth mode joint speed cap, deg/s (default trot.max_speed_dps)")
    ap.add_argument("--dry-run", action="store_true", help="plan and check only")
    ap.add_argument("--plot", nargs="?", const=str(PLOT_OUT),
                    help=f"write a joint-angle plot of the plan (default {PLOT_OUT})")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="  ! %(message)s")
    if a.steps < 0:
        print("--steps must be 0 (until Ctrl+C) or more")
        return 1
    forever = a.steps == 0
    plan_steps = a.steps or 4      # what gets checked (and plotted) up front

    params = trot_params(cfg, stride_mm=a.stride_mm, step_height_deg=a.step_height_deg,
                         phase_ms=a.phase_ms)
    if a.smooth and a.phase_ms is None:
        params.phase_ms = 300      # smooth mode: the speed cap sets the pace, not a minimum
    speed = a.speed or cfg.get("trot", {}).get("max_speed_dps") or \
        cfg["motion"]["max_speed_dps"]
    if not 5 <= speed <= Robot.STREAM_HARD_MAX_DPS:
        print(f"--speed must be 5..{Robot.STREAM_HARD_MAX_DPS:.0f} deg/s")
        return 1
    if a.plot:
        out = Path(a.plot)
        data = (simulate_smooth(cfg, params, a.toward, plan_steps, speed) if a.smooth
                else simulate(cfg, params, a.toward, plan_steps))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render(data))
        print(f"Wrote {out} ({len(data['moves'])} moves, {data['moves'][-1]['t1']:.1f} s)")

    robot = Robot(cfg, bus=NoBus() if a.dry_run else None)
    try:
        gait = TrotGait(robot, params, a.toward)
    except GaitError as e:
        print(f"Can't build the gait: {e}")
        return 1
    walk, _, ok = describe(gait, plan_steps)
    if ok and a.smooth:
        ok = describe_smooth(gait, plan_steps, speed, robot.max_speed_dps)
    if not ok:
        return 1
    if a.dry_run:
        print("Dry run only; nothing moved.")
        return 0

    if forever:
        print(f"\nThe robot will close the claw, stand, then WALK TOWARD LEG {a.toward} UNTIL YOU PRESS Ctrl+C.")
        print("Ctrl+C freezes it; then choose [r] to bring the feet home and stand.")
    else:
        print(f"\nThe robot will close the claw, stand, walk {a.steps} step(s) toward leg {a.toward}, "
              "then bring its feet home.")
    print("Ctrl+C at any time = FREEZE (holds position).")
    if input("Clear area, robot ready? [y/N] ").strip().lower() != "y":
        robot.close()
        return 0
    if not close_before_walking(cfg):
        robot.close()
        return 1

    def show(st, m):
        print(f"  {st.label:<34} margin {m:4.0f} mm")

    def move_wait(t, ms):
        robot.move_wait(t, ms=ms)

    def check_health():
        h = robot.health()
        print(f"  supply {h.min_vin_mv / 1000:.2f} V, hottest {h.max_temp_c} C")
        for w in h.warnings:
            print("  ! " + w)
        if h.critical:
            raise GaitError("critical health warning")

    if a.smooth:
        return run_smooth(robot, gait, a, speed, forever, move_wait, show)

    try:
        try:
            h = robot.health()
            if h.critical:
                print("Health problem, not starting: " + "; ".join(h.warnings))
                return 1
            print("Standing up ...")
            robot.move_wait(robot.named_pose("stand"))
            i, t_walk = 0, time.monotonic()
            while forever or i < a.steps:
                i += 1
                print(f"Step {i}" + ("" if forever else f"/{a.steps}") +
                      f"  (planned distance so far {(i - 1) * params.stride_mm:.0f} mm, "
                      f"{(time.monotonic() - t_walk) / 60:.1f} min)")
                gait.execute(gait.plan_steps(1), move_wait, show)
                check_health()
            print("Bringing feet home ...")
            gait.execute(gait.plan_home(), move_wait, show)
            h = robot.health()
            print(f"Done. Robot is standing. Supply {h.min_vin_mv / 1000:.2f} V, "
                  f"hottest {h.max_temp_c} C")
            return 0
        except (KeyboardInterrupt, GaitError) as e:
            robot.freeze()
            print(f"\nFROZEN ({'Ctrl+C' if isinstance(e, KeyboardInterrupt) else e}). "
                  "Servos are holding.")
            return recover(robot, gait, move_wait, show)
    finally:
        robot.close()


# ---- smooth mode ------------------------------------------------------------------
def describe_smooth(gait: TrotGait, steps: int, speed: float, base_cap: float) -> bool:
    saved = gait.state, gait.next_pair
    walk = gait.smooth_steps(steps, speed)
    gait.state = type(gait.state)(dict(walk[-1]["p1"]), frozenset(), "")
    home = gait.smooth_home(speed)
    gait.state, gait.next_pair = saved
    worst, bad = gait.check_segments(walk + home)
    full = walk[1] if len(walk) > 1 else walk[0]
    print(f"Smooth mode: speed cap {speed:.0f} deg/s"
          + (f" (FASTER than the usual {base_cap:.0f} deg/s cap)" if speed > base_cap else "")
          + f", a point every {gait.TICK_MS} ms")
    print(f"  one step takes {full['ms'] / 1000:.2f} s -> planned body speed "
          f"{gait.p.stride_mm / (full['ms'] / 1000):.0f} mm/s; lowest margin at any "
          f"point {worst:.0f} mm")
    if bad:
        print(f"REFUSING: '{bad}' would go below {gait.p.min_margin_mm:.0f} mm margin.")
        return False
    return True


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


def run_smooth(robot: Robot, gait: TrotGait, a, speed: float, forever: bool,
               move_wait, show) -> int:
    watch = Watch(robot)

    def send(t, ms):
        try:
            robot.stream(t, ms, cap_dps=speed)
        except ValueError as e:
            raise GaitError(str(e)) from None

    try:
        try:
            h = robot.health()
            if h.critical:
                print("Health problem, not starting: " + "; ".join(h.warnings))
                return 1
            print("Standing up ...")
            robot.move_wait(robot.named_pose("stand"))
            i, t_walk = 0, time.monotonic()
            while forever or i < a.steps:
                i += 1
                last = not forever and i == a.steps
                seg = gait.smooth_steps(1, speed, last_eases=last)[0]
                _, bad = gait.check_segments([seg])
                if bad:
                    raise GaitError(f"'{bad}' would go below the balance margin")
                gait.run_segment(seg, send, watch)
                print(f"Step {i}" + ("" if forever else f"/{a.steps}") +
                      f"  {seg['label']}  ({seg['ms'] / 1000:.2f} s; planned distance "
                      f"{i * gait.p.stride_mm:.0f} mm, {(time.monotonic() - t_walk) / 60:.1f} min)")
                if i % 5 == 0 or last:
                    print(watch.line())
            print("Bringing feet home ...")
            for seg in gait.smooth_home(speed):
                gait.run_segment(seg, send, watch)
            print(f"Done. Robot is standing.\n{watch.line()}")
            return 0
        except (KeyboardInterrupt, GaitError) as e:
            robot.freeze()
            print(f"\nFROZEN ({'Ctrl+C' if isinstance(e, KeyboardInterrupt) else e}). "
                  "Servos are holding.")
            print(watch.line())
            return recover(robot, gait, move_wait, show)
    finally:
        robot.close()


def recover(robot: Robot, gait: TrotGait, move_wait, show) -> int:
    while True:
        try:
            c = input("  [r] bring feet home and stand   [h] hold and exit   "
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
                gait.execute(gait.plan_home(), move_wait, show)
                print("Feet home, standing.")
                return 1
            except (KeyboardInterrupt, GaitError) as e:
                robot.freeze()
                print(f"\nFROZEN again ({e or 'Ctrl+C'}).")


# ---- plot -----------------------------------------------------------------------
def render(data: dict) -> str:
    """The wave-gait plot template, with the trot's own title and wording."""
    p = data["params"]
    html = TEMPLATE.read_text()
    for a, b in [
        ("<title>Wave Gait Plan</title>",
         "<title>Trot Gait Plan</title>\n<meta name=\"claude:search\" content=\"Planned servo "
         "angles for a five-legged robot walking with a balance-leg trot. A timeline shows which "
         "diagonal leg pairs are in the air, two line charts show each leg's swing and lift over "
         "time, and a table lists every move with its balance margin.\">"),
        ("Wave gait plan: joint angles over one walk",
         f"Balance-leg trot toward leg {p['order'][0].split()[-1]}: joint angles over one walk"),
        ("shuffle the feet\n      into their staggered start spots, walk, then bring each foot "
         "home. One foot is in the air at a time.",
         "walk step by step, then bring\n      each pair's feet home. Two diagonal legs are in "
         "the air together; the balance leg stays down and skids."),
        ("Each bump is one leg stepping", "Each bump is a diagonal pair stepping together"),
        ("__GAIT_DATA__", json.dumps(data)),
    ]:
        assert a in html, a
        html = html.replace(a, b)
    return html


def simulate(cfg: dict, params, toward: int, steps: int) -> dict:
    """Run the plan against a simulated bus with the robot's own move timing."""
    import pentapod.motion as motion_mod
    from tools.plot_gait import SimBus

    motion_mod.time.sleep = lambda s: None   # simulation: no real waiting
    bus = SimBus()
    robot = Robot(cfg, bus=bus)
    gait = TrotGait(robot, params, toward)
    stand = robot.named_pose("stand")
    for key, j in robot.joints.items():
        if j.enabled:
            bus.pos[j.sid] = j.to_pos(stand[key])[0]
            robot.commanded[j.sid] = bus.pos[j.sid]

    def angles():
        out = {}
        for (leg, name), j in robot.joints.items():
            v = j.to_deg(bus.pos[j.sid]) if j.enabled else params.stand_lift_deg
            if name == "swing":
                v -= robot.swing_rest[leg]
            out[f"{leg}{name[0]}"] = round(v, 2)
        return out

    clock = [0.0]
    points, moves, air, open_ = [{"t": 0.0, **angles()}], [], [], {}
    lane = {l: k for pair in (gait.pair_a, gait.pair_b) for k, l in enumerate(pair)}

    def run(states, seg):
        for st in states:
            t0 = clock[0]
            clock[0] += robot.move(gait.targets(st), ms=params.phase_ms) / 1000
            end = angles()
            points.append({"t": round(clock[0], 3), **end})
            clock[0] += 0.1                       # move_wait settle time
            points.append({"t": round(clock[0], 3), **end})
            gait.advance(st)
            moves.append({"t0": round(t0, 3), "t1": round(clock[0], 3), "label": st.label,
                          "seg": seg, "margin": round(gait.margin(st)), "end": end})
            for l in st.lifted:           # a leg's air time starts with its "up" move
                if l not in open_:
                    open_[l] = {"leg": l, "t0": round(t0, 3), "kind": "step", "lane": lane[l]}
            for l in [l for l in open_ if l not in st.lifted]:   # ... and ends with "down"
                air.append({**open_.pop(l), "t1": round(clock[0], 3)})

    for i in range(steps):
        run(gait.plan_steps(1), f"Step {i + 1}")
    run(gait.plan_home(), "Feet home")
    p = gait.p
    return {
        "params": {"stride": p.stride_mm, "stride_label": f"{p.stride_mm:.0f} mm / step",
                   "heading": p.direction_deg, "height": p.step_height_deg,
                   "phase_ms": p.phase_ms,
                   "order": [f"balance {gait.balance}", f"pair {gait._name(gait.pair_a)}",
                             f"pair {gait._name(gait.pair_b)}"],
                   "stand_lift": p.stand_lift_deg, "rest": robot.swing_rest[1],
                   "braced": [], "speed": robot.max_speed_dps, "cycles": steps},
        "points": points, "moves": moves, "steps": air,
    }


def simulate_smooth(cfg: dict, params, toward: int, steps: int, speed: float) -> dict:
    """Plot data for smooth mode: every streamed point, as the servos receive it."""
    robot = Robot(cfg, bus=NoBus())
    gait = TrotGait(robot, params, toward)

    def angles(t):
        out = {}
        for (leg, name), j in robot.joints.items():
            v = j.to_deg(j.to_pos(t[(leg, name)])[0]) if j.enabled else params.stand_lift_deg
            if name == "swing":
                v -= robot.swing_rest[leg]
            out[f"{leg}{name[0]}"] = round(v, 2)
        return out

    clock = 0.0
    points = [{"t": 0.0, **angles(robot.named_pose("stand"))}]
    moves, air = [], []
    lane = {l: k for pair in (gait.pair_a, gait.pair_b) for k, l in enumerate(pair)}
    walk = gait.smooth_steps(steps, speed)
    gait.state = type(gait.state)(dict(walk[-1]["p1"]), frozenset(), "")
    home = gait.smooth_home(speed)
    for k, seg in enumerate(walk + home):
        t0 = clock
        for _, t in seg["ticks"]:
            clock += gait.TICK_MS / 1000
            points.append({"t": round(clock, 3), **angles(t)})
        worst, _ = gait.check_segments([seg])
        moves.append({"t0": round(t0, 3), "t1": round(clock, 3), "label": seg["label"],
                      "seg": f"Step {k + 1}" if k < len(walk) else "Feet home",
                      "margin": round(worst), "end": points[-1]})
        for l in seg["lifted"]:
            air.append({"leg": l, "t0": round(t0, 3), "t1": round(clock, 3), "kind": "step",
                        "lane": lane[l]})
    p = gait.p
    return {
        "params": {"stride": p.stride_mm,
                   "stride_label": f"{p.stride_mm:.0f} mm / step, smooth, {speed:.0f}°/s cap",
                   "heading": p.direction_deg, "height": p.step_height_deg,
                   "phase_ms": gait.TICK_MS,
                   "order": [f"balance {gait.balance}", f"pair {gait._name(gait.pair_a)}",
                             f"pair {gait._name(gait.pair_b)}"],
                   "stand_lift": p.stand_lift_deg, "rest": robot.swing_rest[1],
                   "braced": [], "speed": speed, "cycles": steps},
        "points": points, "moves": moves, "steps": air,
    }


if __name__ == "__main__":
    sys.exit(main())
