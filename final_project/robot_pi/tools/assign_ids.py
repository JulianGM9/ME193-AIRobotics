"""Interactive servo ID assignment.

Workflow: keep already-assigned servos on the chain and add ONE unassigned servo
at a time. The tool finds the newcomer (an ID not yet in servos.yaml), wiggles it
a few degrees so you can see which one it is, asks which leg/joint it is, writes
the new ID, verifies it, and saves the mapping to config/servos.yaml.

    python -m tools.assign_ids          # normal: add one servo at a time
    python -m tools.assign_ids --solo   # only ONE servo on the bus; finds it by
                                        # broadcast even if its ID clashes with an
                                        # assigned one (also use this to redo a servo)

Ctrl+C at any time makes every servo go limp.
"""

from __future__ import annotations

import argparse
import sys
import time

from pentapod import config
from pentapod.lx16a import BROADCAST_ID, BadPacket, LX16ABus, NoResponse

WIGGLE_UNITS = 20   # 20 units = 4.8 degrees
WIGGLE_MS = 400


def ask(prompt: str) -> str:
    try:
        return input(prompt).strip().lower()
    except EOFError:
        return "q"


def wiggle(bus: LX16ABus, sid: int) -> None:
    """Move ~5 deg toward mid-range and back, twice, then go limp."""
    pos = bus.read_position(sid)
    if not 0 <= pos <= 1000:
        print(f"  Servo reports position {pos}, outside 0..1000. Not wiggling.")
        return
    target = pos + WIGGLE_UNITS if pos < 500 else pos - WIGGLE_UNITS
    try:
        for _ in range(2):
            bus.move(sid, target, WIGGLE_MS)
            time.sleep(WIGGLE_MS / 1000 + 0.15)
            bus.move(sid, pos, WIGGLE_MS)
            time.sleep(WIGGLE_MS / 1000 + 0.15)
    finally:
        bus.set_torque(sid, False)


def find_newcomer(bus: LX16ABus, assigned: dict[int, dict], solo: bool):
    """Return (id, None) or (None, error message)."""
    if solo:
        try:
            return bus.read_id(BROADCAST_ID, timeout=0.05), None
        except BadPacket:
            return None, "More than one servo answered. --solo needs exactly ONE servo on the bus."
        except NoResponse:
            return None, "No servo answered. Check servo power and the connector."

    print("  Scanning IDs 0-253 ...")
    ok, garbled = bus.scan()
    missing = sorted(i for i in assigned if i not in ok)
    new = [i for i in ok if i not in assigned]
    if missing:
        print(f"  WARNING: assigned servo(s) {missing} did not answer. Chain unplugged somewhere?")
    clash = [i for i in garbled if i in assigned]
    if clash:
        return None, (f"The new servo seems to share ID {clash} with an already assigned servo.\n"
                      "  Disconnect everything except the new servo and rerun with --solo.")
    dup = [i for i in garbled if i not in assigned]
    if dup:
        return None, f"Several unassigned servos share ID {dup}. Connect only ONE new servo."
    if len(new) > 1:
        return None, f"More than one unassigned servo found (IDs {new}). Connect only ONE new servo."
    if not new:
        return None, "No new servo found. Check the connector and the BusLinker power switch."
    return new[0], None


def ask_leg_joint() -> tuple[int, str] | None:
    while True:
        a = ask("  Which LEG moved? 1-5 (r = wiggle again, s = skip this servo): ")
        if a in ("r", "s"):
            return a  # type: ignore[return-value]
        if a in {"1", "2", "3", "4", "5"}:
            leg = int(a)
            break
        print("  Please type 1-5, r or s.")
    while True:
        j = ask("  Which JOINT? s = swing (horizontal, on chassis), l = lift (up/down): ")
        if j in ("s", "l"):
            return leg, "swing" if j == "s" else "lift"
        print("  Please type s or l.")


def main() -> int:
    cfg = config.load()
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--solo", action="store_true",
                    help="exactly one servo on the bus; find it by broadcast")
    ap.add_argument("--min-mv", type=int,
                    default=cfg.get("power", {}).get("servo_vin_min_write_mv", 6000),
                    help="refuse to write IDs below this servo voltage")
    args = ap.parse_args()

    print(__doc__)
    print("SAFETY: robot on its stand, legs free to move a few degrees, hands clear.")
    if ask("Ready? [y/N] ") != "y":
        return 0

    bus = LX16ABus(config.load()["serial"]["port"], cfg["serial"]["baudrate"])
    servos = config.load_servos()
    try:
        while True:
            print(f"\nAssigned so far ({len(servos)}/10):")
            for sid, s in sorted(servos.items()):
                print(f"  ID {sid}: leg {s['leg']} {s['joint']}")
            if len(servos) >= 10:
                print("All 10 servos assigned.")
                break
            prompt = ("\nConnect ONE new servo" +
                      (" (and nothing else)" if args.solo else " to the end of the chain") +
                      ". Enter = find it, q = quit: ")
            if ask(prompt) == "q":
                break

            sid, err = find_newcomer(bus, servos, args.solo)
            if err:
                print("  " + err)
                continue
            vin = bus.read_vin_mv(sid)
            print(f"  Found servo at ID {sid}, supply {vin / 1000:.2f} V.")
            if sid in servos:
                print(f"  (Currently mapped as leg {servos[sid]['leg']} {servos[sid]['joint']}.)")
            if vin < args.min_mv:
                print(f"  Voltage below {args.min_mv / 1000:.1f} V: refusing to move or re-ID it. "
                      "Fix servo power first.")
                continue

            print("  Wiggling it now (about 5 degrees, twice). Watch the robot.")
            wiggle(bus, sid)
            while True:
                choice = ask_leg_joint()
                if choice == "r":
                    wiggle(bus, sid)
                    continue
                break
            if choice == "s":
                continue
            leg, joint = choice
            new_id = config.servo_id(leg, joint)
            if new_id in servos and new_id != sid:
                print(f"  ID {new_id} (leg {leg} {joint}) is already assigned. "
                      "If that was a mistake, redo that servo alone with --solo.")
                continue
            if ask(f"  Set ID {sid} -> {new_id} (leg {leg} {joint})? [y/N] ") != "y":
                continue

            if sid != new_id:
                bus.set_id(sid, new_id)
                time.sleep(0.1)
                if not bus.ping(new_id) or bus.ping(sid):
                    print("  VERIFY FAILED: servo did not move to the new ID. Nothing saved.")
                    continue
            servos.pop(sid, None)
            servos[new_id] = {"leg": leg, "joint": joint}
            config.save_servos(servos)
            print(f"  OK: ID {new_id} verified and saved to config/servos.yaml.")
    except KeyboardInterrupt:
        print("\nCtrl+C: making all servos limp.")
    finally:
        bus.unload_all()
        bus.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
