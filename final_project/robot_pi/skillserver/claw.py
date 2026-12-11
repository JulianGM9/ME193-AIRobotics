"""Soft claw on a hobby servo, driven by the Pi's hardware PWM (GPIO18).

Setup (once): signal on GPIO18 = physical pin 12, servo supply ground joined to
a Pi GND pin, and in /boot/firmware/config.txt (then reboot):
    dtoverlay=pwm,pin=18,func=2

Angles use the same scale as tools/hobby_servo.py: 0..range_deg maps onto
min_us..max_us. With the defaults, 90 deg (2000 us) = open, 0 deg (1000 us) = closed.

The PWM keeps running after this process exits, so a closed claw keeps its
grip through a server restart; on startup the current pulse width is read back
so the claw's state is known. Until the first command after a power-up, no
pulses are sent and the state is "unknown".
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

log = logging.getLogger("skillserver.claw")

STEP_S = 0.02          # ramp update period (one 50 Hz servo frame)
JUMP_SETTLE_S = 1.0    # first move: position unknown, so jump and allow this long
PERIOD_NS = 20_000_000


class SysfsPwm:
    def __init__(self, chip: int, channel: int):
        base = Path(f"/sys/class/pwm/pwmchip{chip}")
        if not base.exists():
            raise OSError(f"{base} not found (dtoverlay=pwm,pin=18,func=2 missing?)")
        self.dir = base / f"pwm{channel}"
        if not self.dir.exists():
            (base / "export").write_text(str(channel))
        for _ in range(50):              # udev needs a moment to set permissions
            try:
                if self._r("period") != PERIOD_NS:
                    self._w("period", PERIOD_NS)
                break
            except PermissionError:
                time.sleep(0.05)
        else:
            raise OSError(f"no permission to write {self.dir}/period")

    def _r(self, name: str) -> int:
        return int((self.dir / name).read_text().strip() or 0)

    def _w(self, name: str, value: int) -> None:
        (self.dir / name).write_text(str(value))

    def current_us(self) -> float | None:
        """Pulse width already being output (e.g. left by a previous run), or None."""
        if self._r("enable") and self._r("duty_cycle") > 0:
            return self._r("duty_cycle") / 1000
        return None

    def set_us(self, us: float) -> None:
        self._w("duty_cycle", int(round(us)) * 1000)
        if not self._r("enable"):
            self._w("enable", 1)


class FakePwm:
    """Dry run: remembers the pulse width, drives nothing."""

    def __init__(self):
        self.us: float | None = None

    def current_us(self) -> float | None:
        return self.us

    def set_us(self, us: float) -> None:
        self.us = us
        log.info("DRY-RUN claw pulse %d us", us)


class Claw:
    def __init__(self, cfg: dict, pwm):
        self.min_us, self.max_us = float(cfg["min_us"]), float(cfg["max_us"])
        if not 500 <= self.min_us < self.max_us <= 2500:
            raise ValueError("claw min_us/max_us must be within 500..2500, min < max")
        self.range_deg = float(cfg["range_deg"])
        self.open_deg, self.closed_deg = float(cfg["open_deg"]), float(cfg["closed_deg"])
        self.speed = float(cfg.get("speed_dps", 60))
        self.pwm = pwm
        self.us = pwm.current_us()

    def deg_to_us(self, deg: float) -> float:
        deg = min(self.range_deg, max(0.0, deg))
        return self.min_us + (self.max_us - self.min_us) * deg / self.range_deg

    @property
    def state(self) -> str:
        if self.us is None:
            return "unknown"
        tol = 0.03 * (self.max_us - self.min_us)
        if abs(self.us - self.deg_to_us(self.open_deg)) <= tol:
            return "open"
        if abs(self.us - self.deg_to_us(self.closed_deg)) <= tol:
            return "closed"
        return "partly_open"

    def move_to(self, deg: float, check) -> bool:
        """Ramp to `deg` at the speed limit. `check()` runs before every update and
        may raise (stop / e-stop): the claw then holds where it got to.
        Returns False if it was already there."""
        target = self.deg_to_us(deg)
        if self.us is None:                      # unknown position: jump, then wait
            check()
            self.pwm.set_us(target)
            self.us = target
            end = time.monotonic() + JUMP_SETTLE_S
            while time.monotonic() < end:
                check()
                time.sleep(STEP_S)
            return True
        if abs(target - self.us) < 1:
            return False
        us_per_step = self.speed * (self.max_us - self.min_us) / self.range_deg * STEP_S
        start = self.us
        n = max(1, int(abs(target - start) / us_per_step + 0.999))
        for k in range(1, n + 1):
            check()
            us = start + (target - start) * k / n
            self.pwm.set_us(us)
            self.us = us
            time.sleep(STEP_S)
        return True


def open_claw(cfg: dict | None, dry_run: bool) -> Claw | None:
    """The claw, or None (skill not offered) if disabled or the PWM isn't set up."""
    if not cfg or not cfg.get("enabled", False):
        return None
    try:
        pwm = FakePwm() if dry_run else SysfsPwm(int(cfg.get("pwmchip", 0)),
                                                 int(cfg.get("channel", 0)))
        return Claw(cfg, pwm)
    except (OSError, ValueError) as e:
        log.warning("claw not available: %s", e)
        return None


def close_before_walking(robot_cfg: dict) -> bool:
    """Walking tools call this first: an open claw touches the ground and stops the
    robot moving. Closes it (ramped; the first move after power-up jumps). Prints
    what happened. Returns False if Ctrl+C stopped it (the claw then holds)."""
    claw = open_claw(robot_cfg.get("claw"), dry_run=False)
    if claw is None:
        print("  ! Claw not available (no PWM on GPIO18): if it is fitted and open, "
              "it will drag on the ground.")
        return True
    if claw.state == "closed":
        print("  Claw already closed.")
        return True
    print("  Closing the claw first (open, it touches the ground) ...")
    try:
        claw.move_to(claw.closed_deg, lambda: None)
    except KeyboardInterrupt:
        print("\n  Claw stopped where it was (holding). Not walking.")
        return False
    print("  Claw closed.")
    return True
