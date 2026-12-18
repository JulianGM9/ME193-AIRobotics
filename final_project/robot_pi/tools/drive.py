"""Drive Rocky with the keyboard.

    python -m tools.drive                 # real robot
    python -m tools.drive --dry-run       # nothing moves (servos and claw simulated)
    python -m tools.drive --speed 45      # faster legs (default robot.yaml trot.max_speed_dps)
    python -m tools.drive --stride 100    # longer steps (default robot.yaml drive.stride_mm)

HOLD a key to walk, release it to stop (it finishes the step, then stands):

    W / up      forward: toward leg 1 (the taped leg)
    S / down    backward: away from leg 1
    A / left    left:  toward leg 2 (72 deg left of forward)
    D / right   right: toward leg 5 (72 deg right of forward)
    1 - 5       toward that leg
    J / L       turn left / right on the spot
    I / K       raise / lower the body; it then walks at that height

    O           open the claw        C   close the claw
    SPACE       FREEZE now and hold; then R = feet home and stand again
    H           voltage, temperature, claw
    ?           show the keys
    Q           quit: stand, open the claw
    Ctrl+C      freeze and exit, holding

The claw stays as you leave it: you can walk and turn with it open.
On a Mac, letters may not repeat when held: use the arrow keys, or --latch (press
once to walk, X to stop; it does NOT stop by itself if the connection drops).

Don't run this with the skill server, the console or pose: only one program can
use the servo bus. The driving itself is in pentapod/drive.py.
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import re
import select
import sys
import termios
import tty

from pentapod import config
from pentapod.drive import Drive
from pentapod.gait import GaitError
from pentapod.motion import Robot
from pentapod.trot import trot_params
from skillserver.claw import open_claw
from skillserver.fakebus import FakeBus
from tools.console import other_server_running
from tools.pose import shutdown_settings

KEYS_HELP = __doc__.split("stands):\n")[1].split("The claw closes")[0].rstrip()
ARROWS = {"A": "w", "B": "s", "C": "d", "D": "a"}     # ESC [ A = up, ...
WASD_LEG = {"w": (1, 0), "s": (1, 180), "a": (2, 0), "d": (5, 0)}  # (leg, added degrees)


def parse_keys(text: str) -> list[str]:
    """Raw terminal input -> keys. Arrows become w/a/s/d; other escapes are dropped."""
    out = []
    for m in re.finditer(r"\x1b[\[O]([0-9;]*)([A-Za-z~])|\x1b|([^\x1b])", text):
        if m.group(3):
            out.append(m.group(3).lower())
        elif m.group(2) in ARROWS:
            out.append(ARROWS[m.group(2)])
    return out


def drive_options(cfg: dict) -> dict:
    """robot.yaml `drive:` settings that go straight to Drive()."""
    d = cfg.get("drive", {})
    return {k: d[k] for k in ("turn_swing_deg", "height_min_mm", "height_mm_s") if k in d}


def headings(robot: Robot) -> dict[str, float]:
    h = {k: robot.leg_angle[leg] + add for k, (leg, add) in WASD_LEG.items()}
    h.update({str(leg): robot.leg_angle[leg] for leg in robot.legs})
    return h


def handle(drv: Drive, ways: dict[str, float], keys: list[str]) -> None:
    if " " in keys:                 # freeze beats anything else typed with it
        drv.freeze()
        return
    for k in keys:
        if k in ways:
            drv.drive(ways[k])
        elif k in "jl":
            drv.turn(1 if k == "j" else -1)
        elif k in "ik":
            drv.raise_body(1 if k == "i" else -1)
        elif k == "x":
            drv.stop()
        elif k in "oc":
            drv.claw(k == "o")
        elif k == "r":
            drv.reset()
        elif k == "q":
            drv.quit()
        elif k == "?":
            print(KEYS_HELP)
        elif k == "h":
            s = drv.status()
            v, t = s["servo_v_min"], s["servo_temp_max"]
            print(f"  {s['state']} | claw {s['claw'] or 'not available'} | "
                  + (f"servos {v:.2f} V, hottest {t} C" if v else "no servo readings yet"))


def key_loop(drv: Drive, ways: dict[str, float]) -> None:
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)           # keys arrive one by one, unechoed; Ctrl+C still works
        termios.tcflush(fd, termios.TCIFLUSH)
        while drv.alive():
            if select.select([fd], [], [], 0.05)[0]:
                data = os.read(fd, 1024)
                if not data:        # terminal gone
                    drv.freeze()
                    drv.quit()
                    break
                handle(drv, ways, parse_keys(data.decode(errors="ignore")))
        drv.join()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="nothing moves")
    ap.add_argument("--speed", type=float, help="joint speed cap while walking, deg/s")
    ap.add_argument("--stride", type=float, dest="stride_mm", help="mm per step")
    ap.add_argument("--latch", action="store_true", help="press once to walk, X to stop")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="  ! %(message)s")
    if not sys.stdin.isatty():
        print("Run this in a terminal: it reads single key presses.")
        return 1
    if a.stride_mm is not None and a.stride_mm <= 0:
        print("--stride must be more than 0")
        return 1
    pid = None if a.dry_run else other_server_running()
    if pid:
        print(f"The skill server is running (pid {pid}). Stop it first: only one program "
              "can drive the servos.")
        return 1

    cfg = config.load()
    speed = a.speed or cfg.get("trot", {}).get("max_speed_dps") or cfg["motion"]["max_speed_dps"]
    # As in tools/trot.py --smooth: the speed cap sets the pace, not a minimum time.
    stride = a.stride_mm or cfg.get("drive", {}).get("stride_mm")
    params = trot_params(cfg, stride_mm=stride, phase_ms=300)
    robot = Robot(cfg, bus=FakeBus(config.load_servos()) if a.dry_run else None)
    try:
        claw = open_claw(cfg.get("claw"), dry_run=a.dry_run)
        try:
            drv = Drive(robot, params, speed, claw, shutdown_settings(),
                        hold_s=math.inf if a.latch else 0.8,
                        say=lambda s: print("  " + s, flush=True),
                        **drive_options(cfg))
        except GaitError as e:
            print(f"Can't drive with these settings: {e}")
            return 1
        print("Drive Rocky" + (" (DRY RUN: nothing moves)" if a.dry_run else ""))
        print(KEYS_HELP)
        if not a.dry_run:
            print("\nRocky will STAND UP first. Clear the area around it.")
            if input("Ready? [y/N] ").strip().lower() != "y":
                return 0
        try:
            drv.start()
            key_loop(drv, headings(robot))
        except KeyboardInterrupt:
            drv.freeze()
            drv.quit()
            drv.join(3)
    except KeyboardInterrupt:
        print()
    finally:
        robot.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
