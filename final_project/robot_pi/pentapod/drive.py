"""Live driving: walk in a heading for as long as someone keeps asking for it.

UI-independent: tools/drive.py (keyboard) is one front end; a joystick or phone
app can call the same methods. All of them are thread-safe and return at once:

    drive(heading_deg)   walk this way. Must be REPEATED at least every hold_s
                         seconds: if the calls stop (key released, app closed,
                         connection lost), the robot finishes its step and stands.
    turn(direction)      spin on the spot, +1 left / -1 right. Repeat it like drive()
    raise_body(dir)      +1 up / -1 down, for as long as it is repeated, like drive().
                         Rocky then walks and turns at that height
    stop()               finish the current step, bring the feet home, stand
    freeze()             stop NOW and hold, latched until reset()
    reset()              after a freeze: feet home, stand, ready to drive again
    claw(True / False)   open / close. Walking stops first; then it stays as it is
                         while driving (at the standing height it clears the ground)
    set_speed(dps)       joint speed cap, from the next step on
    set_stride(mm)       step length; if walking, the feet go home first
    quit()               stop, then the shutdown protocol (claw opens, stand)
    status()             dict for a UI to show

Headings are degrees counter-clockwise from leg 1. The trot walks along a leg's
axis, so a heading snaps to the nearest of 10 directions, 36 deg apart: toward
each leg, or directly away from it (the same gait with the stride reversed, the
balance leg trailing). Changing direction brings the feet home first.

One worker thread owns the servos and the claw; the methods above only leave
requests for it.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import replace

from pentapod.gait import GaitError, GaitParams
from pentapod.motion import Robot
from pentapod.trot import TrotGait, TrotState, TurnGait, Watch

log = logging.getLogger("pentapod.drive")

IDLE_S = 0.1           # worker period while standing still
TURN, HEIGHT = 0, -1   # used in place of a leg number in `way`
TOP_MARGIN_DEG = 1.5   # stay this far inside the tightest leg's lift limit


def cap(text: str) -> str:
    return text[:1].upper() + text[1:]


class Frozen(Exception):
    """freeze() was called while something was moving."""


class Drive:
    def __init__(self, robot: Robot, params: GaitParams, speed_dps: float, claw=None,
                 shutdown: dict | None = None, hold_s: float = 0.8, say=print,
                 turn_swing_deg: float = 40.0, height_min_mm: float = 285.0,
                 height_mm_s: float = 12.0):
        self.r, self.params, self.stride = robot, params, params.stride_mm
        self.turn_swing = turn_swing_deg
        self.lift = params.stand_lift_deg       # current height, as thigh angle (- = tall)
        self.lift_top = min(self.lift, TOP_MARGIN_DEG + max(
            j.deg_range[0] for j in robot.enabled() if j.name == "lift"))
        self.lift_low = max(self.lift, self._lift_for(height_min_mm))
        self.height_mm_s = height_mm_s
        self.set_speed(speed_dps)
        self._claw, self._sc, self.hold_s, self.say = claw, shutdown or {}, hold_s, say
        self.watch = Watch(robot)
        self.state = "starting"     # starting / standing / walking / height / claw /
        #                             frozen / off
        self.reason = ""
        self.gait: TrotGait | None = None
        self.way: tuple[int, int] | None = None     # (leg, +1 toward / -1 away);
        #                                             leg TURN = +1 left / -1 right
        self.pace = 0.0             # planned mm/s (turning: deg/s) of the last step, no slip
        self._lock = threading.Lock()
        self._want: tuple[int, int] | None = None
        self._want_until = 0.0
        self._claw_req: bool | None = None
        self._reset = False
        self._quit = False
        self._freeze = threading.Event()
        self._thread = threading.Thread(target=self._run, name="drive", daemon=True)
        self._check_stride(self.stride)     # refuse bad settings now, not across the floor

    # ---- requests (any thread) ---------------------------------------------------
    def start(self) -> None:
        self._thread.start()

    def drive(self, heading_deg: float) -> None:
        self._ask(self.snap(heading_deg))

    def turn(self, direction: int) -> None:
        if direction not in (1, -1):
            raise ValueError("direction must be 1 (left) or -1 (right)")
        self._ask((TURN, direction))

    def raise_body(self, direction: int) -> None:
        if direction not in (1, -1):
            raise ValueError("direction must be 1 (up) or -1 (down)")
        self._ask((HEIGHT, direction))

    def _ask(self, way: tuple[int, int]) -> None:
        with self._lock:
            if self.state != "frozen" and not self._freeze.is_set() and not self._quit:
                self._want = way
                self._want_until = time.monotonic() + self.hold_s

    def set_speed(self, dps: float) -> None:
        if not 5 <= dps <= Robot.STREAM_HARD_MAX_DPS:
            raise GaitError(f"speed must be 5..{Robot.STREAM_HARD_MAX_DPS:.0f} deg/s")
        self.speed = float(dps)

    def set_stride(self, mm: float) -> None:
        self._check_stride(mm)
        self.stride = float(mm)

    def stop(self) -> None:
        with self._lock:
            self._want = None

    def freeze(self) -> None:
        with self._lock:
            self._freeze.set()
            self._want = self._claw_req = None
            self._reset = False

    def reset(self) -> None:
        with self._lock:
            if self.state == "frozen":
                self._reset = True

    def claw(self, opening: bool) -> None:
        with self._lock:
            if self.state != "frozen" and not self._freeze.is_set() and not self._quit:
                self._want = None
                self._claw_req = opening

    def quit(self) -> None:
        with self._lock:
            self._quit = True
            self._want = self._claw_req = None

    def alive(self) -> bool:
        return self._thread.is_alive()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    def status(self) -> dict:
        w, gait, way = self.watch, self.gait, self.way
        walking = self.state == "walking"
        return {"state": self.state, "reason": self.reason,
                "direction": self.describe(way) if walking and way else None,
                "stopping": walking and self._want is None,
                "lifted": sorted(gait.state.lifted) if gait else [],
                "speed": self.speed, "stride": self.stride,
                "turning": walking and way is not None and way[0] == TURN,
                "height_mm": round(self.r.foot_drop_mm(self.lift)),
                "height_range": [round(self.r.foot_drop_mm(a))
                                 for a in (self.lift_low, self.lift_top)],
                "pace": round(self.pace) if walking else None,     # mm/s, or deg/s turning
                "claw": self._claw.state if self._claw else None,
                "servo_v_min": min(w.vin.values()) / 1000 if w.vin else None,
                "servo_temp_max": max(w.temp.values()) if w.temp else None}

    # ---- directions ----------------------------------------------------------------
    def snap(self, heading_deg: float) -> tuple[int, int]:
        def off(way):
            leg, sign = way
            a = self.r.leg_angle[leg] + (0 if sign > 0 else 180)
            return abs((heading_deg - a + 180) % 360 - 180)
        return min(((l, s) for l in self.r.legs for s in (1, -1)), key=off)

    @staticmethod
    def describe(way: tuple[int, int]) -> str:
        if way[0] == TURN:
            return "turning left" if way[1] > 0 else "turning right"
        return f"{'toward' if way[1] > 0 else 'away from'} leg {way[0]}"

    def _make_gait(self, leg: int, sign: int, stride: float,
                   lift: float | None = None) -> TrotGait:
        p = replace(self.params, stand_lift_deg=self.lift if lift is None else lift)
        if leg == TURN:
            return TurnGait(self.r, p, sign, self.turn_swing)
        return TrotGait(self.r, replace(p, stride_mm=sign * stride), leg)

    def _check_stride(self, stride: float) -> None:
        if not 10 <= stride <= 200:
            raise GaitError("stride must be 10..200 mm")
        for lift in (self.lift_top, self.lift_low):     # it may be raised / lowered later
            for leg in [TURN] + self.r.legs:
                for sign in (1, -1):
                    self._check_way(leg, sign, stride, lift)

    def _check_way(self, leg: int, sign: int, stride: float, lift: float) -> None:
        g = self._make_gait(leg, sign, stride, lift)
        plan = g.plan_steps(6)
        _, bad = g.check(plan)
        problems = g.check_limits(plan)
        if bad:
            problems.append(f"'{bad.label}' leaves only {g.margin(bad):.0f} mm balance margin")
        if problems:
            raise GaitError(f"unsafe {self.describe((leg, sign))}: " + "; ".join(problems))

    # ---- worker ----------------------------------------------------------------------
    def _run(self) -> None:
        try:
            try:
                self._check_health()
                self.say("Standing up ...")
                self._move(self.r.pose(0, self.lift))
                self._set("standing", "Standing. Ready to drive.")
            except Exception as e:  # noqa: BLE001
                self._frozen(e)
            while True:
                try:
                    if not self._once():
                        break
                except Exception as e:  # noqa: BLE001  (bus, gait, health: always hold)
                    self._frozen(e)
        finally:
            self.state = "off"

    def _once(self) -> bool:
        """One step, one claw move, or one idle wait. False = finished."""
        if self.state == "frozen":
            if self._quit:
                self.say("Exiting frozen: servos hold, nothing moves.")
                return False
            with self._lock:
                go, self._reset = self._reset, False
                if go:
                    self._freeze.clear()
                    self._want = None
                    self.state = "starting"
            if go:
                self._recover()
            else:
                time.sleep(IDLE_S)
            return True
        self._check()
        with self._lock:
            if self._want and time.monotonic() > self._want_until:
                self._want = None
            want, claw_req, quitting = self._want, self._claw_req, self._quit

        # Anything but "carry on the same way" starts with the feet at home.
        if not self._home() and (want is None or not self._same_gait(want)):
            speed = self.speed      # set_speed() may change it while this segment runs
            self._run_segment(self.gait.smooth_home(speed)[0], speed)
            return True
        if quitting:
            self._shutdown()
            return False
        if claw_req is not None:
            with self._lock:
                self._claw_req = None
            self._move_claw(claw_req)
        elif want and want[0] == HEIGHT and self._height_left(want[1]):
            self._change_height(want)
        elif want and want[0] != HEIGHT:
            self._step(want)
        else:
            if self.state != "standing":
                self._set("standing", "Standing.")
            self.watch()
            self._freeze.wait(IDLE_S)
        return True

    def _step(self, want: tuple[int, int]) -> None:
        if not self._same_gait(want):
            self.gait, self.way = self._make_gait(*want, self.stride), want
            self.state = "standing"
        speed = self.speed
        seg = self.gait.smooth_steps(1, speed, last_eases=False)[0]
        moved = (abs(self.gait.turn_deg(seg)) if isinstance(self.gait, TurnGait)
                 else abs(self.gait.p.stride_mm))
        self.pace = moved * 1000 / seg["ms"]
        if self.state != "walking":
            self._set("walking", cap(self.describe(want) if want[0] == TURN
                                      else f"walking {self.describe(want)}"))
        self._run_segment(seg, speed)

    def _lift_for(self, height_mm: float) -> float:
        g = self.r.cfg["geometry_mm"]
        return -math.degrees(math.asin((height_mm - g["shin"]) / g["thigh"]))

    def _height_left(self, sign: int) -> bool:
        """Is there room to go further up (+1) / down (-1)?"""
        return self.lift > self.lift_top if sign > 0 else self.lift < self.lift_low

    def _change_height(self, want: tuple[int, int]) -> None:
        """Move the body straight up / down while asked to. The feet are at home; they
        slide a little in / out, because the thighs swing on an arc."""
        sign = want[1]
        self.gait = self.way = None             # the next gait is built for the new height
        self._set("height", "Raising" if sign > 0 else "Lowering")
        dt = TrotGait.TICK_MS / 1000
        t_next = time.monotonic()
        while self._want == want and time.monotonic() < self._want_until \
                and self._height_left(sign):
            self._check()
            h = self.r.foot_drop_mm(self.lift) + sign * self.height_mm_s * dt
            lift = min(self.lift_low, max(self.lift_top, self._lift_for(h)))
            self.r.stream(self.r.pose(0, lift), TrotGait.TICK_MS, cap_dps=self.speed)
            self.lift = lift
            self.watch()
            t_next += dt
            time.sleep(max(0.0, t_next - time.monotonic()))
        self._set("standing", f"Standing, {self.r.foot_drop_mm(self.lift):.0f} mm tall.")

    def _run_segment(self, seg: dict, speed: float) -> None:
        _, bad = self.gait.check_segments([seg])
        if bad:
            raise GaitError(f"'{bad}' would go below the balance margin")

        def between():
            self._check()
            self.watch()
        self.gait.run_segment(
            seg, lambda t, ms: self.r.stream(t, ms, cap_dps=speed), between)

    def _move_claw(self, opening: bool) -> None:
        if self._claw is None:
            self.say("Claw not available (no PWM on GPIO18).")
            return
        self.state = "claw"
        self._claw.move_to(self._claw.open_deg if opening else self._claw.closed_deg, self._check)
        self._set("standing", f"Claw {self._claw.state}.")

    def _move(self, targets, ms: int | None = None) -> None:
        """Speed-capped move that a freeze can interrupt."""
        self._check()
        end = time.monotonic() + self.r.move(targets, ms) / 1000 + 0.1
        while time.monotonic() < end:
            self._check()
            time.sleep(0.02)

    def _recover(self) -> None:
        self._check_health()
        self.say("Bringing the feet home ...")
        if self.gait:
            self.gait.execute(self.gait.plan_home(), self._move, between=self._check)
        self._move(self.r.pose(0, self.lift))
        self.reason = ""
        self._set("standing", "Standing. Ready to drive.")

    def _shutdown(self) -> None:
        """skillserver.yaml `shutdown:`, as in the other tools. Already standing here."""
        self._check_health()
        if self._sc.get("open_claw", True) and self._claw and self._claw.state != "open":
            self._move_claw(True)
        target = self._sc.get("legs_to", "stand")
        if target and target != "hold":
            self._move(self.r.named_pose(target))
        self.say(f"Stopped in the {target} pose; servos are holding.")

    # ---- helpers -----------------------------------------------------------------------
    def _set(self, state: str, text: str) -> None:
        self.state = state
        self.say(text)

    def _same_gait(self, want: tuple[int, int]) -> bool:
        return (self.gait is not None and want == self.way
                and (want[0] == TURN or abs(self.gait.p.stride_mm) == self.stride))

    def _home(self) -> bool:
        st: TrotState | None = self.gait.state if self.gait else None
        return st is None or (not st.lifted and all(abs(p) < 1e-6 for p in st.offsets.values()))

    def _check(self) -> None:
        if self._freeze.is_set():
            raise Frozen("freeze")

    def _check_health(self) -> None:
        h = self.r.health()
        for w in h.warnings:
            self.say("! " + w)
        if h.critical:
            raise GaitError("critical health problem")

    def _frozen(self, why: Exception) -> None:
        with self._lock:
            self._freeze.set()
            self._want = self._claw_req = None
            self._reset = False
            self.state, self.reason = "frozen", str(why) or type(why).__name__
        try:
            self.r.freeze()
        except Exception as e:  # noqa: BLE001
            log.error("could not send the stop command: %s", e)
        self.say(f"FROZEN ({self.reason}). Servos are holding.")
