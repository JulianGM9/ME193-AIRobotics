"""Phase 4: interactive pose tester.

    python -m tools.pose

Every move is clamped to calibrated limits, speed-capped (motion.max_speed_dps)
and synchronised. Health (servo voltage/temperature, Pi undervoltage) is
checked before and after each move.

Ctrl+C DURING a move = freeze: servos stop and HOLD (no drop).
q (or Ctrl+C at the prompt) = quit with the shutdown protocol, the same as the
skill server and tools/console.py (skillserver.yaml `shutdown:`): open the claw,
then move the legs straight to the stand pose. Skipped
for the legs if the servo supply is critically low. Ctrl+C again = stop, hold.

Also: w = wave a leg (same sequence as the skill server's `wave`), o / g = open /
grip with the claw (GPIO18 hardware PWM; only if fitted and set up).
"""

from __future__ import annotations

import logging
import sys

from pentapod import config
from pentapod.motion import Robot
from pentapod.moves import plan_wave, sit_moves
from skillserver.claw import open_claw

MIN_MARGIN_MM = 30  # below this, lifting a leg on the ground is considered unsafe

MENU = """
  c  direction check: zero pose, then every leg +10 deg CCW and thigh +10 deg up
  z  zero pose (legs at rest angle, thighs level)
  s  stand        i  sit
  1-5  raise / lower that leg
  w  wave a leg: lift it high and shake it (from stand or sit; asks which leg)
  o  open claw    g  grip (close claw)
  r  read joint angles        h  health report
  f  freeze (hold in place)   l  limp  (ONLY on the stand or when sitting!)
  ?  menu         q  quit: claw opens, legs go to stand (Ctrl+C then = stop and hold)
"""


class PoseTool:
    def __init__(self, robot: Robot, claw=None):
        self.r = robot
        self.claw = claw
        self.base: dict | None = None   # current pose, before any leg raises
        self.base_name: str | None = None   # "stand" / "sit" / "zero" when base is one
        self.raised: set[int] = set()
        self.raise_deg = robot.cfg["poses"].get("leg_raise_deg", 30)

    # ---- helpers ------------------------------------------------------------
    def targets(self) -> dict:
        t = dict(self.base)
        for leg in self.raised:
            t[(leg, "lift")] = self.base[(leg, "lift")] + self.raise_deg
        return t

    def support(self, exclude: set[int] = frozenset()) -> list[int]:
        return [l for l in self.r.legs
                if l not in exclude and l not in self.raised and self.r.can_support(l)]

    def report_health(self, quiet_if_ok: bool = False) -> bool:
        h = self.r.health()
        if not (quiet_if_ok and not h.warnings):
            print(f"  supply min {h.min_vin_mv / 1000:.2f} V, hottest servo {h.max_temp_c} C"
                  + ("" if h.warnings else ", all OK"))
        for w in h.warnings:
            print("  ! " + w)
        return not h.critical

    def go(self, targets: dict, label: str) -> bool:
        if not self.report_health(quiet_if_ok=True):
            print("  Not moving: fix the critical problem above first.")
            return False
        print(f"  -> {label}")
        try:
            dur = self.r.move_wait(targets)
        except KeyboardInterrupt:
            self.r.freeze()
            self.base = None
            self.base_name = None
            self.raised.clear()
            print("\n  FROZEN in place (holding). Pick a pose to continue.")
            return False
        print(f"     done ({dur / 1000:.1f} s)")
        if not self.report_health(quiet_if_ok=True):
            self.r.freeze()
            print("  FROZEN because of the critical warning above.")
        return True

    def show_balance(self) -> None:
        sup = self.support()
        m = self.r.stability_margin_mm(self.targets(), sup)
        print(f"  Balance on the ground: supporting legs {sup}, margin {m:.0f} mm"
              + ("" if m >= MIN_MARGIN_MM else "  <-- would TIP"))

    # ---- commands -----------------------------------------------------------
    def pose(self, name: str, label: str) -> None:
        self.raised.clear()
        if self.go(self.r.named_pose(name), label):
            self.base = self.r.named_pose(name)
            self.base_name = name
            self.show_balance()

    def direction_check(self) -> None:
        self.pose("zero", "zero pose")
        if self.base is None:
            return
        print("  Watch now: EVERY leg should swing COUNTER-CLOCKWISE (viewed from above)"
              " and every thigh should go UP.")
        t = {k: v + 10 for k, v in self.r.named_pose("zero").items()}
        if self.go(t, "+10 deg swing, +10 deg lift"):
            self.base = t
            self.base_name = None
            print("  Any leg that went the other way has the wrong direction in servos.yaml.")

    def toggle_leg(self, leg: int) -> None:
        if self.base is None:
            print("  Choose a pose first (z, s or i).")
            return
        if not self.r.can_lift(leg):
            print(f"  Leg {leg}'s lift servo is disabled; it can't raise.")
            return
        if leg in self.raised:
            self.raised.discard(leg)
            self.go(self.targets(), f"lower leg {leg}")
            return
        sup = self.support(exclude={leg})
        self.raised.add(leg)
        m = self.r.stability_margin_mm(self.targets(), sup)
        print(f"  Raising leg {leg} leaves {sup} on the ground: balance margin {m:.0f} mm.")
        if m < MIN_MARGIN_MM:
            print("  !! On the ground this would TIP the robot over.")
            if input("  Continue anyway (only if it is ON THE STAND)? [y/N] ").strip().lower() != "y":
                self.raised.discard(leg)
                return
        if not self.go(self.targets(), f"raise leg {leg}"):
            self.raised.discard(leg)

    def wave(self) -> None:
        if self.base is None or self.base_name not in ("stand", "sit") or self.raised:
            print("  Wave starts from stand (s) or sit (i), with no leg raised.")
            return
        try:
            leg = int(input("  Wave which leg (1-5)? ").strip())
            txt = input("  How many shakes (1-5) [3]? ").strip()
            shakes = int(txt) if txt else 3
        except ValueError:
            print("  Not a number; cancelled.")
            return
        if leg not in self.r.legs or not 1 <= shakes <= 5:
            print("  Leg must be 1-5 and shakes 1-5; cancelled.")
            return
        try:
            plan = plan_wave(self.r, self.base, leg, shakes,
                             standing=self.base_name == "stand", min_margin_mm=MIN_MARGIN_MM)
        except ValueError as e:
            print(f"  Can't wave: {e}")
            return
        print(f"  Leg {leg} goes up to {plan.lift_deg:.0f} deg and shakes "
              f"+/-{plan.amplitude_deg:.0f} deg" + ("" if plan.margin_mm is None else
              f"; the other 4 legs hold the body with {plan.margin_mm:.0f} mm margin") + ".")
        for targets, label in plan.moves:
            if not self.go(targets, label):
                return                    # frozen (Ctrl+C or a health problem): holding
        print("  Wave done.")

    def claw_to(self, opening: bool) -> None:
        if self.claw is None:
            print("  No claw: needs the servo signal on GPIO18 and "
                  "'dtoverlay=pwm,pin=18,func=2' in /boot/firmware/config.txt.")
            return
        print(f"  -> claw {'open' if opening else 'close (grip)'}"
              + ("  (first move: jumps straight there)" if self.claw.state == "unknown" else ""))
        try:
            moved = self.claw.move_to(self.claw.open_deg if opening else self.claw.closed_deg,
                                      lambda: None)
        except KeyboardInterrupt:
            print("\n  Claw stopped where it was (holding).")
            return
        print(f"     claw {self.claw.state}" + ("" if moved else " (already there)"))

    def read(self) -> None:
        for (leg, name), deg in self.r.read_angles().items():
            j = self.r.joints[(leg, name)]
            rel = "" if name == "lift" or deg is None else \
                f" (rest {deg - self.r.swing_rest[leg]:+6.1f})"
            print(f"  leg {leg} {name:<5} {('?' if deg is None else f'{deg:+6.1f}')} deg{rel}"
                  + ("" if j.enabled else "   [disabled]"))

    def shutdown(self, sc: dict) -> str:
        """Shutdown protocol, as in SkillServer.shutdown_moves(). Returns a summary."""
        done = []
        try:
            if sc.get("open_claw", True) and self.claw and self.claw.state != "open":
                print("  -> claw open")
                self.claw.move_to(self.claw.open_deg, lambda: None)
                done.append("claw opened")
            target = sc.get("legs_to", "stand")
            if target and target != "hold":
                h = self.r.health()
                if h.critical:
                    done.append("legs held (" + "; ".join(h.warnings) + ")")
                else:
                    moves = []
                    if sc.get("via_sit", False) and \
                            (self.base_name not in ("stand", "sit", target) or self.raised):
                        moves += sit_moves(self.r, self.r.read_angles())   # optional
                    moves.append((self.r.named_pose(target), f"legs to {target} pose"))
                    for t, label in moves:
                        print(f"  -> {label}")
                        self.r.move_wait(t)
                    done.append(f"legs to {target} pose")
        except KeyboardInterrupt:
            self.r.freeze()
            done.append("shutdown moves stopped early; holding")
        return "; ".join(done) or "nothing to do"

    def run(self) -> None:
        print(MENU)
        while True:
            try:
                cmd = input("pose> ").strip().lower()
            except (KeyboardInterrupt, EOFError):
                print()
                break
            if cmd == "q":
                break
            elif cmd == "?":
                print(MENU)
            elif cmd == "c":
                self.direction_check()
            elif cmd == "z":
                self.pose("zero", "zero pose")
            elif cmd == "s":
                self.pose("stand", "stand")
            elif cmd == "i":
                self.pose("sit", "sit")
            elif cmd in {str(l) for l in self.r.legs}:
                self.toggle_leg(int(cmd))
            elif cmd == "w":
                self.wave()
            elif cmd == "o":
                self.claw_to(True)
            elif cmd == "g":
                self.claw_to(False)
            elif cmd == "r":
                self.read()
            elif cmd == "h":
                self.report_health()
            elif cmd == "f":
                self.r.freeze()
                self.base = None
                self.raised.clear()
                print("  Frozen (holding).")
            elif cmd == "l":
                if input("  Limp drops a standing robot. Sure? [y/N] ").strip().lower() == "y":
                    self.r.limp()
                    self.base = None
                    self.raised.clear()
                    print("  All servos limp.")
            elif cmd:
                print("  Unknown command; ? for menu.")


def main() -> int:
    logging.basicConfig(level=logging.WARNING, format="  ! %(message)s")
    print(__doc__)
    robot = Robot()
    off = [f"{j.sid} (leg {j.leg} {j.name})" for j in robot.joints.values() if not j.enabled]
    if off:
        print("Disabled servos (never commanded): " + ", ".join(off))
    print("Rest swing angles (deg CCW from straight out): " +
          ", ".join(f"leg {l}: {a:.0f}" for l, a in robot.swing_rest.items()))
    print("\nSTART ON THE STAND, feet clear of everything.")
    summary = "holding"
    try:
        claw = open_claw(robot.cfg.get("claw"), dry_run=False)
        print("Claw: " + (claw.state if claw else "not available (no PWM on GPIO18)"))
        tool = PoseTool(robot, claw)
        tool.run()
        sc = shutdown_settings()
        print(f"Shutting down: releasing the claw and moving the legs to "
              f"{sc.get('legs_to', 'stand')} (Ctrl+C to stop and hold) ...")
        summary = tool.shutdown(sc)
    finally:
        robot.close()
    print(f"Exited: {summary}.")
    return 0


def shutdown_settings() -> dict:
    """The skill server's `shutdown:` settings, so every tool shuts down alike."""
    import yaml
    try:
        with open(config.ROOT / "config" / "skillserver.yaml") as f:
            return (yaml.safe_load(f) or {}).get("shutdown") or {}
    except OSError:
        return {}


if __name__ == "__main__":
    sys.exit(main())
