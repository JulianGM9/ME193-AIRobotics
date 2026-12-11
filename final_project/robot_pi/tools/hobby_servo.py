"""Move a standard 3-wire hobby servo (power, ground, signal) from a Pi GPIO pin.

    python -m tools.hobby_servo                       # GPIO17, safe 1000-2000 us range
    python -m tools.hobby_servo --min-us 600 --max-us 2400 --range-deg 180
    python -m tools.hobby_servo --hw                  # hardware PWM on GPIO18: no jitter

Pulses come from lgpio (software-timed, any pin) or, with --hw, from the Pi's
PWM peripheral (exact timing, no jitter). --hw needs the signal on GPIO18
(physical pin 12) and this line in /boot/firmware/config.txt, then a reboot:
    dtoverlay=pwm,pin=18,func=2

The Pi only sends the signal (50 Hz pulses, made by lgpio). The servo is powered
from its own supply, whose GROUND MUST BE CONNECTED TO A Pi GND PIN, or the
signal has no reference and the servo jitters or ignores it.

Angles map linearly onto the pulse range: 0 deg = --min-us, --range-deg = --max-us.
Every command is clamped to that range. The default 1000-2000 us is the range
every hobby servo accepts; widen it carefully once you know the servo.

Commands at the prompt:
    <number>     go to that angle (deg), ramped at --speed deg/s
    us <number>  go to a raw pulse width (microseconds)
    c            centre        min / max    the ends of the range
    sweep        min -> max -> centre, slowly
    off          stop sending pulses (most servos then go limp)
    ?            help          q            stop pulses and quit

The first move after starting (or after `off`) jumps straight to the target: the
script can't know where the servo was. Ctrl+C during a move stops the ramp and
holds the servo where it got to.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import lgpio

STEP_S = 0.02   # ramp update period (one servo frame at 50 Hz)


class HobbyServo:
    def __init__(self, pin: int, min_us: int, max_us: int, range_deg: float, speed_dps: float):
        if not 500 <= min_us < max_us <= 2500:
            raise ValueError("pulse range must be within 500..2500 us, with min < max")
        self.pin, self.min_us, self.max_us = pin, min_us, max_us
        self.range_deg, self.speed = range_deg, speed_dps
        self.h = lgpio.gpiochip_open(0)
        lgpio.gpio_claim_output(self.h, pin, 0)
        self.us: float | None = None   # last pulse sent (None = not driving)

    # ---- conversions ----------------------------------------------------------
    def deg_to_us(self, deg: float) -> float:
        return self.min_us + (self.max_us - self.min_us) * deg / self.range_deg

    def us_to_deg(self, us: float) -> float:
        return (us - self.min_us) * self.range_deg / (self.max_us - self.min_us)

    def clamp(self, us: float) -> float:
        return min(self.max_us, max(self.min_us, us))

    # ---- output ----------------------------------------------------------------
    def _send(self, us: float) -> None:
        lgpio.tx_servo(self.h, self.pin, int(round(us)), 50)
        self.us = us

    def go_us(self, target: float) -> None:
        """Ramp to `target` us at the speed limit (jump if not driving yet)."""
        target = self.clamp(target)
        if self.us is None:
            self._send(target)
            return
        us_per_step = self.speed * (self.max_us - self.min_us) / self.range_deg * STEP_S
        start = self.us
        n = max(1, int(abs(target - start) / us_per_step + 0.999))
        for k in range(1, n + 1):
            self._send(start + (target - start) * k / n)
            time.sleep(STEP_S)

    def off(self) -> None:
        lgpio.tx_servo(self.h, self.pin, 0)
        self.us = None

    def close(self) -> None:
        try:
            self.off()
        finally:
            lgpio.gpio_free(self.h, self.pin)
            lgpio.gpiochip_close(self.h)


class HwPwmServo(HobbyServo):
    """Same servo, but pulses come from the hardware PWM (sysfs). Exact timing."""

    PERIOD_NS = 20_000_000   # 50 Hz

    def __init__(self, chip: int, channel: int, min_us: int, max_us: int, range_deg: float,
                 speed_dps: float):
        if not 500 <= min_us < max_us <= 2500:
            raise ValueError("pulse range must be within 500..2500 us, with min < max")
        self.pin, self.min_us, self.max_us = 18, min_us, max_us
        self.range_deg, self.speed = range_deg, speed_dps
        base = Path(f"/sys/class/pwm/pwmchip{chip}")
        if not base.exists():
            raise ValueError(f"{base} not found: is 'dtoverlay=pwm,pin=18,func=2' in "
                             "/boot/firmware/config.txt, and did you reboot?")
        self.dir = base / f"pwm{channel}"
        if not self.dir.exists():
            (base / "export").write_text(str(channel))
        for _ in range(50):          # udev needs a moment to set group permissions
            try:
                self._w("period", self.PERIOD_NS)
                break
            except PermissionError:
                time.sleep(0.05)
        else:
            raise ValueError(f"no permission to write {self.dir}/period "
                             "(is user rocky in the gpio group?)")
        self._w("duty_cycle", 0)
        self._w("enable", 1)         # duty 0 = no pulses yet
        self.us = None

    def _w(self, name: str, value: int) -> None:
        (self.dir / name).write_text(str(value))

    def _send(self, us: float) -> None:
        self._w("duty_cycle", int(round(us)) * 1000)
        self.us = us

    def off(self) -> None:
        self._w("duty_cycle", 0)
        self.us = None

    def close(self) -> None:
        try:
            self.off()
        finally:
            self._w("enable", 0)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pin", type=int, default=17, help="BCM GPIO number (default 17)")
    ap.add_argument("--min-us", type=int, default=1000, help="pulse at 0 deg (default 1000)")
    ap.add_argument("--max-us", type=int, default=2000, help="pulse at max angle (default 2000)")
    ap.add_argument("--range-deg", type=float, default=90.0,
                    help="angle that --max-us corresponds to (default 90: 1000-2000 us is "
                         "about 90 deg on most servos)")
    ap.add_argument("--speed", type=float, default=60.0, help="ramp speed, deg/s (default 60)")
    ap.add_argument("--hw", action="store_true",
                    help="hardware PWM on GPIO18 (physical pin 12) instead of lgpio")
    ap.add_argument("--pwmchip", type=int, default=0, help="--hw: sysfs pwmchip (default 0)")
    ap.add_argument("--channel", type=int, default=0, help="--hw: PWM channel (default 0)")
    a = ap.parse_args()

    try:
        if a.hw:
            s = HwPwmServo(a.pwmchip, a.channel, a.min_us, a.max_us, a.range_deg, a.speed)
        else:
            s = HobbyServo(a.pin, a.min_us, a.max_us, a.range_deg, a.speed)
    except (ValueError, OSError, lgpio.error) as e:
        print(f"Can't start: {e}")
        return 1
    centre = (a.min_us + a.max_us) / 2
    src = "hardware PWM" if a.hw else "lgpio (software timing)"
    print(f"Servo on GPIO{s.pin} via {src}: 0..{a.range_deg:.0f} deg = "
          f"{a.min_us}..{a.max_us} us, ramp {a.speed:.0f} deg/s. Not sending pulses yet.")
    print("Type ? for commands. The first move jumps straight to its target.")

    def show():
        if s.us is None:
            print("  (not driving: servo free)")
        else:
            print(f"  at {s.us_to_deg(s.us):5.1f} deg  ({s.us:.0f} us)")

    try:
        while True:
            try:
                cmd = input("servo> ").strip().lower()
            except EOFError:
                break
            if not cmd:
                continue
            try:
                if cmd in ("q", "quit", "exit"):
                    break
                elif cmd in ("?", "h", "help"):
                    print(__doc__.split("Commands at the prompt:")[1].split("The first")[0])
                elif cmd == "off":
                    s.off()
                elif cmd == "c":
                    s.go_us(centre)
                elif cmd == "min":
                    s.go_us(a.min_us)
                elif cmd == "max":
                    s.go_us(a.max_us)
                elif cmd == "sweep":
                    for t in (a.min_us, a.max_us, centre):
                        s.go_us(t)
                        time.sleep(0.3)
                elif cmd.startswith("us"):
                    s.go_us(float(cmd[2:]))
                else:
                    deg = float(cmd)
                    if not 0 <= deg <= a.range_deg:
                        print(f"  clamped to 0..{a.range_deg:.0f} deg")
                    s.go_us(s.deg_to_us(deg))
                show()
            except ValueError:
                print("  ? not understood (type ? for commands)")
            except KeyboardInterrupt:
                print("\n  stopped: holding here")
                show()
    except KeyboardInterrupt:
        print()
    finally:
        s.close()
        print("Pulses off. Bye.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
