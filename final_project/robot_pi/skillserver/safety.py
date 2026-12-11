"""Motion gate (stop can never be overtaken by a late move) and health snapshots."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict, dataclass, field

from pentapod.lx16a import LX16AError
from pentapod.motion import Key, Robot, pi_throttled
from skillserver.contract import Reject

log = logging.getLogger("skillserver.safety")

POSE_TOL_DEG = 5.0


class Stopped(Exception):
    """Raised inside a skill when a stop/e-stop arrives. `reason` is the ack code."""

    def __init__(self, reason: str = "stopped"):
        super().__init__(reason)
        self.reason = reason


class MotionGate:
    """All motion goes through here.

    The gate lock makes "check the stop flag, then send a move" atomic with
    respect to freeze(): once freeze() returns, no further move can reach the
    bus until clear() is called.
    """

    def __init__(self, robot: Robot):
        self.robot = robot
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.reason = "stopped"

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def check(self) -> None:
        if self._stop.is_set():
            raise Stopped(self.reason)

    def precheck(self, targets: dict[Key, float]) -> None:
        """Reject any target the motion layer would have to clamp."""
        for key, deg in targets.items():
            j = self.robot.joints[key]
            if j.enabled and j.to_pos(deg)[1]:
                lo, hi = j.deg_range
                raise Reject("unsafe", f"leg {key[0]} {key[1]} {deg:.1f} deg outside "
                             f"calibrated {lo:.1f}..{hi:.1f}")

    def move_wait(self, targets: dict[Key, float], ms: int | None = None) -> int:
        self.precheck(targets)
        with self._lock:
            self.check()
            dur = self.robot.move(targets, ms)
        # Wakes immediately on stop instead of sleeping out the move.
        if self._stop.wait(dur / 1000 + 0.1):
            raise Stopped(self.reason)
        return dur

    def stream(self, targets: dict[Key, float], ms: int, cap_dps: float) -> None:
        """One point of a smooth trajectory (no waiting). Same stop guarantee as
        move_wait(): checked and sent under the gate lock."""
        self.precheck(targets)
        with self._lock:
            self.check()
            try:
                self.robot.stream(targets, ms, cap_dps=cap_dps)
            except ValueError as e:      # a planning bug: never send a too-fast point
                raise Reject("unsafe", str(e)) from None

    def request_stop(self, reason: str = "stopped") -> None:
        """Signal-handler safe: no lock, no bus. Makes the next check() / move_wait()
        raise Stopped; the caller then freezes the servos with freeze()."""
        self.reason = reason
        self._stop.set()

    def sleep(self, s: float) -> None:
        if self._stop.wait(s):
            raise Stopped(self.reason)

    def freeze(self, reason: str = "stopped") -> float:
        """Stop and hold. Safe from any thread. Returns ms spent getting the bus."""
        t0 = time.perf_counter()
        with self._lock:
            self.reason = reason
            self._stop.set()
            try:
                self.robot.freeze()
            except LX16AError as e:  # keep going: the flag alone blocks further moves
                log.error("freeze: bus error %s", e)
        return (time.perf_counter() - t0) * 1000

    def clear(self) -> None:
        with self._lock:
            self._stop.clear()
            self.reason = "stopped"


@dataclass
class HealthSnapshot:
    ts: float = 0.0
    servo_v_min: float | None = None
    servo_v_max: float | None = None
    servo_temp_max: int | None = None
    torque_on: int = 0                 # how many enabled servos have torque on
    not_answering: list[int] = field(default_factory=list)
    pi_undervolt_now: bool = False
    pi_undervolt_since_boot: bool = False
    joints: dict[str, float | None] = field(default_factory=dict)
    pose: str = "unknown"

    def as_dict(self) -> dict:
        return asdict(self)


def read_health(robot: Robot) -> HealthSnapshot:
    s = HealthSnapshot(ts=time.time())
    vins, temps = [], []
    for j in robot.enabled():
        try:
            vins.append(robot.bus.read_vin_mv(j.sid))
            temps.append(robot.bus.read_temp_c(j.sid))
            s.torque_on += robot.bus.read_torque_enabled(j.sid)
        except LX16AError:
            s.not_answering.append(j.sid)
    if vins:
        s.servo_v_min, s.servo_v_max = min(vins) / 1000, max(vins) / 1000
        s.servo_temp_max = max(temps)
    thr = pi_throttled()
    s.pi_undervolt_now = bool(thr and thr & 0x1)
    s.pi_undervolt_since_boot = bool(thr and thr & 0x10000)
    angles = robot.read_angles()
    s.joints = {f"{leg}.{name}": (None if a is None else round(a, 1))
                for (leg, name), a in angles.items()}
    s.pose = classify_pose(robot, angles, s.torque_on)
    return s


def classify_pose(robot: Robot, angles: dict[Key, float | None], torque_on: int) -> str:
    if torque_on == 0:
        return "limp"
    for name in ("stand", "sit", "zero"):
        target = robot.named_pose(name)
        if all(angles.get(k) is not None and abs(angles[k] - v) <= POSE_TOL_DEG
               for k, v in target.items() if robot.joints[k].enabled):
            return name
    return "unknown"


def power_problem(h: HealthSnapshot, hc: dict, *, during: bool) -> Reject | None:
    """Voltage/temperature check. `during` = a skill is running (abort thresholds)."""
    if h.not_answering:
        return Reject("fault", f"servos not answering: {h.not_answering}")
    if h.servo_v_min is None:
        return Reject("fault", "no servo readings")
    vmin = (hc["vin_abort_mv"] if during else hc["vin_refuse_mv"]) / 1000
    if h.servo_v_min < vmin:
        return Reject("low_voltage", f"servo supply {h.servo_v_min:.2f} V < {vmin:.1f} V")
    if h.servo_v_max > hc["vin_max_mv"] / 1000:
        return Reject("over_voltage", f"servo supply {h.servo_v_max:.2f} V > "
                      f"{hc['vin_max_mv'] / 1000:.1f} V")
    tmax = hc["temp_abort_c"] if during else hc["temp_refuse_c"]
    if h.servo_temp_max >= tmax:
        return Reject("too_hot", f"servo at {h.servo_temp_max} C (limit {tmax} C)")
    return None
