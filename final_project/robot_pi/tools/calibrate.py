"""Phase 3: jog each servo and record its safe limits, zero pose and direction.

    python -m tools.calibrate

For each servo you mark, in raw servo positions (0..1000, 0.24 deg/unit):
  min / max  - just BEFORE a cable pulls tight or parts touch
  zero       - swing servo: leg pointing straight out from the body centre
               lift servo:  thigh level (horizontal)
  direction  - whether increasing position moves the leg counter-clockwise
               (swing, viewed from above) / up (lift)

Saved to config/servos.yaml AND each servo's internal angle-limit register.
While a servo is selected its register limits are opened to 0..1000 so you
can explore; they are restored/written when you leave it.

SPACE = emergency stop (all servos limp).  Ctrl+C = all servos limp and exit.
"""

from __future__ import annotations

import os
import select
import sys
import termios
import time
import tty
from contextlib import contextmanager

from pentapod import config
from pentapod.lx16a import DEG_PER_UNIT, LX16ABus, LX16AError

SMALL, BIG = 4, 20          # jog steps in units: ~1 deg, ~5 deg
SMALL_MS, BIG_MS = 200, 600  # slow moves
STALL_UNITS = 20            # target vs actual mismatch that means "blocked"

JOG_HELP = """
  d / RIGHT  position +1 deg      D  position +5 deg
  a / LEFT   position -1 deg      A  position -5 deg
  l  go limp (move it by hand)    h  hold at current position
  [  mark MIN    ]  mark MAX     z  mark ZERO
  g  go to ZERO (slowly)          s  save this servo
  p  print position               q  back to menu
  SPACE  EMERGENCY STOP (all limp)   ?  this help
"""


# ---- terminal helpers ------------------------------------------------------
@contextmanager
def cbreak():
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)  # single keys, Ctrl+C still works
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def getkey(timeout: float | None = None) -> str | None:
    fd = sys.stdin.fileno()
    if not select.select([fd], [], [], timeout)[0]:
        return None
    ch = os.read(fd, 1).decode(errors="ignore")
    if ch == "\x1b":
        seq = ""
        while select.select([fd], [], [], 0.02)[0] and len(seq) < 2:
            seq += os.read(fd, 1).decode(errors="ignore")
        return {"[C": "RIGHT", "[D": "LEFT", "[A": "UP", "[B": "DOWN"}.get(seq, "ESC")
    return ch


def flush_keys() -> None:
    """Drop keys typed during a move so held-down keys don't queue up motion."""
    termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)


def ask_yn(prompt: str) -> bool:
    print(prompt + " [y/n] ", end="", flush=True)
    while True:
        k = getkey()
        if k in ("y", "Y", "n", "N"):
            print(k)
            return k in ("y", "Y")


class EStop(Exception):
    pass


# ---- jogging one servo ------------------------------------------------------
class Jogger:
    def __init__(self, bus: LX16ABus, sid: int, servos: dict, cfg: dict):
        self.bus, self.sid, self.servos = bus, sid, servos
        self.entry = servos[sid]
        self.warn_c = cfg.get("power", {}).get("servo_temp_warn_c", 60)
        self.marks = {k: self.entry.get(k) for k in ("min", "max", "zero")}
        self.held = False
        self.target = None
        self.lo, self.hi = 0, 1000  # jog range

    def say(self, msg: str) -> None:
        print("  " + msg, flush=True)

    def status(self, actual: int | None = None) -> None:
        if actual is None:
            actual = self.bus.read_position(self.sid)
        m = {k: ("--" if v is None else v) for k, v in self.marks.items()}
        self.say(f"pos {actual:4d} ({actual * DEG_PER_UNIT:5.1f} deg)  "
                 f"{'HOLD' if self.held else 'limp'}  |  min {m['min']}  "
                 f"max {m['max']}  zero {m['zero']}")

    def limp(self) -> None:
        self.bus.set_torque(self.sid, False)
        self.held = False

    def hold(self) -> None:
        pos = self.bus.read_position(self.sid)
        if not 0 <= pos <= 1000:
            self.say(f"Position {pos} is outside 0..1000. Move the leg by hand into range first.")
            return
        self.target = pos
        self.bus.move(self.sid, pos, 300)  # engage torque where it already is
        self.held = True
        self.status(pos)

    def move_to(self, new: int, ms: int) -> None:
        new = max(self.lo, min(self.hi, new))
        if new == self.target:
            self.say(f"At the end of the allowed range ({self.lo}..{self.hi}).")
            return
        self.bus.move(self.sid, new, ms)
        self.target = new
        time.sleep(ms / 1000 + 0.15)
        flush_keys()
        actual = self.bus.read_position(self.sid)
        if abs(actual - new) > STALL_UNITS:
            self.limp()
            self.say(f"!! Servo stopped at {actual}, short of target {new}: something may be "
                     "blocking it. Went LIMP. Check the leg, then press h to hold.")
        self.status(actual)

    def step(self, delta: int) -> None:
        if not self.held:
            self.say("Servo is limp. Press h to hold first.")
            return
        self.move_to(self.target + delta, SMALL_MS if abs(delta) <= SMALL else BIG_MS)

    def go_zero(self) -> None:
        z = self.marks["zero"]
        if z is None:
            self.say("ZERO not marked yet.")
            return
        if not self.held:
            self.hold()
            if not self.held:
                return
        dist = abs(z - self.target)
        self.move_to(z, max(SMALL_MS, int(dist * 25)))  # ~10 deg/s

    def mark(self, key: str) -> None:
        pos = self.bus.read_position(self.sid)
        if not 0 <= pos <= 1000:
            clamped = max(0, min(1000, pos))
            if key == "zero":
                self.say(f"Position {pos} is outside the commandable 0..1000 range, so it "
                         "can't be ZERO. The servo horn may need re-mounting; tell Claude.")
                return
            # Pulling a limit inward toward the middle is always on the safe side.
            self.say(f"Position {pos} is outside the commandable range; using {clamped} "
                     f"(about {abs(pos - clamped) * DEG_PER_UNIT:.0f} deg inside your mark).")
            pos = clamped
        self.marks[key] = pos
        self.say(f"Marked {key.upper()} = {pos} ({pos * DEG_PER_UNIT:.1f} deg)")

    def save(self) -> None:
        mn, mx, z = self.marks["min"], self.marks["max"], self.marks["zero"]
        if None in (mn, mx, z):
            self.say("Mark MIN, MAX and ZERO before saving.")
            return
        lo, hi = sorted((mn, mx))
        if not lo < z < hi:
            self.say(f"ZERO {z} must lie between the limits {lo}..{hi}.")
            return
        if hi - lo < 20:
            self.say("Limits are less than 5 deg apart. That looks wrong.")
            return
        if self.entry["joint"] == "swing":
            q = ("When position INCREASED (d key), did the leg swing COUNTER-CLOCKWISE "
                 "viewed from above?")
        else:
            q = "When position INCREASED (d key), did the leg move UP?"
        direction = 1 if ask_yn("  " + q) else -1
        self.bus.set_angle_limits(self.sid, lo, hi)
        time.sleep(0.05)
        readback = tuple(self.bus.read_angle_limits(self.sid))
        if readback != (lo, hi):
            self.say(f"!! Register readback {readback} != {(lo, hi)}. Not saved.")
            return
        self.entry.update(min=lo, max=hi, zero=z, direction=direction)
        config.save_servos(self.servos)
        self.lo, self.hi = lo, hi
        self.say(f"SAVED: limits {lo}..{hi}, zero {z}, direction {direction:+d} "
                 "(servo register + servos.yaml). Jogging now stays inside these limits.")

    def run(self) -> None:
        e = self.entry
        print(f"\n=== Servo {self.sid}: leg {e['leg']} {e['joint'].upper()} ===")
        print("  ZERO means: " + ("leg pointing straight out from the body centre."
                                   if e["joint"] == "swing" else "thigh level (horizontal)."))
        print(JOG_HELP)
        self.bus.set_angle_limits(self.sid, 0, 1000)  # open register for exploring
        try:
            with cbreak():
                self.hold()
                last_check = time.monotonic()
                while True:
                    k = getkey(timeout=2.0)
                    if time.monotonic() - last_check > 5:
                        last_check = time.monotonic()
                        t = self.bus.read_temp_c(self.sid)
                        if t >= self.warn_c:
                            self.limp()
                            self.say(f"!! Servo at {t} C. Went limp to cool down.")
                    if k is None:
                        continue
                    if k == " ":
                        raise EStop
                    if k in ("d", "RIGHT"):
                        self.step(+SMALL)
                    elif k == "D":
                        self.step(+BIG)
                    elif k in ("a", "LEFT"):
                        self.step(-SMALL)
                    elif k == "A":
                        self.step(-BIG)
                    elif k == "l":
                        self.limp()
                        self.say("LIMP. Move it by hand; marks still read the real position.")
                    elif k == "h":
                        self.hold()
                    elif k == "[":
                        self.mark("min")
                    elif k == "]":
                        self.mark("max")
                    elif k == "z":
                        self.mark("zero")
                    elif k == "g":
                        self.go_zero()
                    elif k == "s":
                        self.save()
                    elif k == "p":
                        self.status()
                    elif k == "?":
                        print(JOG_HELP)
                    elif k == "q":
                        break
        finally:
            self.limp()
            # Re-apply saved limits (the register was opened to 0..1000 above).
            if "min" in self.entry and "max" in self.entry:
                self.bus.set_angle_limits(self.sid, self.entry["min"], self.entry["max"])


# ---- menu -------------------------------------------------------------------
def print_table(servos: dict) -> None:
    print(f"\n{'ID':>3} {'leg':>3} {'joint':<5} {'min':>5} {'max':>5} {'zero':>5} "
          f"{'range deg':>9} {'dir':>4}")
    for sid, s in sorted(servos.items()):
        if "min" in s:
            rng = f"{(s['max'] - s['min']) * DEG_PER_UNIT:.0f}"
            print(f"{sid:>3} {s['leg']:>3} {s['joint']:<5} {s['min']:>5} {s['max']:>5} "
                  f"{s['zero']:>5} {rng:>9} {s['direction']:>+4d}")
        else:
            print(f"{sid:>3} {s['leg']:>3} {s['joint']:<5} {'not calibrated':>26}")


def verify(bus: LX16ABus, servos: dict) -> None:
    print()
    for sid, s in sorted(servos.items()):
        try:
            reg = tuple(bus.read_angle_limits(sid))
        except LX16AError as e:
            print(f"  {sid}: no reply ({e})")
            continue
        want = (s["min"], s["max"]) if "min" in s else None
        ok = "OK" if want == reg else ("not calibrated" if want is None else f"MISMATCH (config {want})")
        print(f"  {sid}: register {reg[0]}..{reg[1]}  {ok}")


def main() -> int:
    cfg = config.load()
    servos = config.load_servos()
    if len(servos) != 10:
        print(f"servos.yaml has {len(servos)} servos, expected 10. Run tools.assign_ids first.")
        return 1
    print(__doc__)
    print("SAFETY: robot ON ITS STAND, all feet off the ground, hands clear of the legs.")
    if input("Ready? [y/N] ").strip().lower() != "y":
        return 0

    bus = LX16ABus(cfg["serial"]["port"], cfg["serial"]["baudrate"])
    min_mv = cfg.get("power", {}).get("servo_vin_min_write_mv", 6000)
    try:
        for sid in servos:
            v = bus.read_vin_mv(sid)
            if v < min_mv:
                print(f"Servo {sid} reads {v / 1000:.2f} V, below {min_mv / 1000:.1f} V. Fix power first.")
                return 1
        while True:
            print_table(servos)
            cmd = input("\nServo ID to jog, v = verify registers, q = quit: ").strip().lower()
            if cmd == "q":
                break
            if cmd == "v":
                verify(bus, servos)
                continue
            if not cmd.isdigit() or int(cmd) not in servos:
                print("Unknown servo ID.")
                continue
            try:
                Jogger(bus, int(cmd), servos, cfg).run()
            except EStop:
                bus.unload_all()
                print("\n!! EMERGENCY STOP: all servos limp.")
            except (LX16AError, ValueError) as e:
                bus.unload_all()
                print(f"\n!! Error: {e}\n   All servos limp; nothing further was saved "
                      "for this servo. Back to the menu.")
    except KeyboardInterrupt:
        print("\nCtrl+C: all servos limp.")
    finally:
        bus.unload_all()
        bus.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
