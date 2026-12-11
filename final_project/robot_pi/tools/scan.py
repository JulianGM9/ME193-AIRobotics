"""Scan the servo bus. READ-ONLY: sends no motion or write commands.

Usage:  python -m tools.scan [--port PORT] [--start 0] [--end 253]
"""

from __future__ import annotations

import argparse
import sys

from pentapod import config
from pentapod.lx16a import BROADCAST_ID, DEG_PER_UNIT, BadPacket, LX16ABus, NoResponse

READS_PER_SERVO = 5


def probe(bus: LX16ABus, sid: int) -> str:
    """'ok', 'bad' (garbled reply), or 'none'."""
    for _ in range(2):
        try:
            bus.read_id(sid)
            return "ok"
        except BadPacket:
            return "bad"
        except NoResponse:
            continue
    return "none"


def detail(bus: LX16ABus, sid: int) -> dict:
    """Read status several times; count errors to spot ID collisions."""
    errors, positions, vins, temps = 0, [], [], []
    for _ in range(READS_PER_SERVO):
        for fn, out in ((bus.read_position, positions),
                        (bus.read_vin_mv, vins),
                        (bus.read_temp_c, temps)):
            try:
                out.append(fn(sid))
            except (BadPacket, NoResponse):
                errors += 1
    info = {"id": sid, "errors": errors, "positions": positions,
            "vin": vins, "temp": temps}
    for key, fn in (("limits", bus.read_angle_limits),
                    ("offset", bus.read_angle_offset),
                    ("torque", bus.read_torque_enabled),
                    ("mode", bus.read_motor_mode),
                    ("led_err", bus.read_led_error)):
        try:
            info[key] = fn(sid)
        except (BadPacket, NoResponse):
            info[key] = None
            errors += 1
    info["errors"] = errors
    return info


def main() -> int:
    cfg = config.load()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", default=cfg["serial"]["port"])
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--end", type=int, default=253)
    args = ap.parse_args()
    warn_mv = cfg.get("power", {}).get("servo_vin_warn_mv", 6500)
    warn_c = cfg.get("power", {}).get("servo_temp_warn_c", 60)

    try:
        bus = LX16ABus(args.port, cfg["serial"]["baudrate"])
    except Exception as e:  # noqa: BLE001
        print(f"Cannot open {args.port}: {e}")
        return 2

    with bus:
        print(f"Scanning IDs {args.start}..{args.end} on {args.port} ...")
        found, garbled = [], []
        for sid in range(args.start, args.end + 1):
            r = probe(bus, sid)
            if r == "ok":
                found.append(sid)
                print(f"  ID {sid:3d}: responds")
            elif r == "bad":
                garbled.append(sid)
                print(f"  ID {sid:3d}: GARBLED reply")

        # Broadcast ID read: clean answer only if exactly one servo is present.
        try:
            bid = bus.read_id(BROADCAST_ID)
            bcast = f"clean reply, ID {bid} (consistent with a single servo, or all sharing ID {bid})"
        except BadPacket:
            bcast = "garbled (several servos answered at once)"
        except NoResponse:
            bcast = "no reply"

        print()
        if not found and not garbled:
            print("No servos responded.")
            print("Check: servo power on (BusLinker LED), barrel-jack voltage 6-8.4 V,")
            print("servo cable plugged into the BusLinker bus header, and USB cable.")
            print(f"Broadcast ID read: {bcast}")
            return 1

        print(f"{'ID':>3} {'pos':>5} {'deg':>6} {'V':>5} {'C':>3} {'limits':>10} "
              f"{'offs':>4} {'torq':>4} {'mode':>4} {'errs':>4}  notes")
        problems = 0
        for sid in found + garbled:
            d = detail(bus, sid)
            notes = []
            pos = d["positions"][-1] if d["positions"] else None
            vin = d["vin"][-1] if d["vin"] else None
            tmp = max(d["temp"]) if d["temp"] else None
            if d["errors"]:
                notes.append(f"{d['errors']} read errors -> duplicate ID?")
            if len(d["positions"]) > 1 and max(d["positions"]) - min(d["positions"]) > 10:
                notes.append("position readings jump -> duplicate ID?")
            if vin is not None and vin < warn_mv:
                notes.append("LOW VOLTAGE")
            if vin is not None and vin > 8400:
                notes.append("VOLTAGE ABOVE 8.4V RATING")
            if tmp is not None and tmp >= warn_c:
                notes.append("HOT")
            if d.get("mode") and d["mode"][0] != 0:
                notes.append("in MOTOR mode, not servo mode")
            if d.get("led_err"):
                pass  # LED_ERROR register is an alarm-enable mask, not a fault flag
            problems += bool(notes)
            lim = d.get("limits")
            mode = d.get("mode")
            print(f"{sid:3d} "
                  f"{pos if pos is not None else '?':>5} "
                  f"{(f'{pos * DEG_PER_UNIT:.1f}' if pos is not None else '?'):>6} "
                  f"{(f'{vin / 1000:.2f}' if vin else '?'):>5} "
                  f"{tmp if tmp is not None else '?':>3} "
                  f"{(f'{lim[0]}-{lim[1]}' if lim else '?'):>10} "
                  f"{d.get('offset') if d.get('offset') is not None else '?':>4} "
                  f"{({True: 'on', False: 'off'}.get(d.get('torque'), '?')):>4} "
                  f"{(mode[0] if mode else '?'):>4} "
                  f"{d['errors']:>4}  {'; '.join(notes)}")

        print()
        print(f"Responding IDs: {found}" + (f"   garbled: {garbled}" if garbled else ""))
        print(f"Broadcast ID read: {bcast}")
        print(f"Total corrupted packets seen: {bus.bad_packets}")
        if problems:
            print("Some servos have notes above. See the explanation before moving on.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
