"""Motion layer: leg-relative angles, clamped to calibrated limits, synced moves.

Angle conventions (degrees):
  swing: 0 = leg pointing straight out from the body centre, + = counter-clockwise
         viewed from above
  lift:  0 = thigh level, + = thigh up (foot rises), - = thigh down (body rises)

Every command passes through Joint.to_pos(), which clamps to the calibrated
min/max. The servos' own angle-limit registers are a second, independent layer.
"""

from __future__ import annotations

import logging
import math
import subprocess
import time
from dataclasses import dataclass

from pentapod import config
from pentapod.lx16a import DEG_PER_UNIT, LX16ABus, LX16AError

log = logging.getLogger("pentapod")

Key = tuple[int, str]  # (leg, "swing" | "lift")


@dataclass
class Joint:
    sid: int
    leg: int
    name: str
    lo: int
    hi: int
    zero: int
    direction: int
    enabled: bool = True

    def to_pos(self, deg: float) -> tuple[int, bool]:
        """Leg-relative degrees -> servo position, clamped. Returns (pos, was_clamped)."""
        raw = round(self.zero + self.direction * deg / DEG_PER_UNIT)
        pos = max(self.lo, min(self.hi, raw))
        return pos, pos != raw

    def to_deg(self, pos: int) -> float:
        return self.direction * (pos - self.zero) * DEG_PER_UNIT

    @property
    def deg_range(self) -> tuple[float, float]:
        a, b = self.to_deg(self.lo), self.to_deg(self.hi)
        return (min(a, b), max(a, b))


@dataclass
class Health:
    min_vin_mv: int
    max_temp_c: int
    pi_undervolt_now: bool
    pi_undervolt_since_boot: bool
    warnings: list[str]
    critical: bool


def pi_throttled() -> int | None:
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True,
                             text=True, timeout=1).stdout
        return int(out.strip().split("=")[1], 16)
    except Exception:  # noqa: BLE001
        return None


class Robot:
    def __init__(self, cfg: dict | None = None, servos: dict | None = None,
                 bus: LX16ABus | None = None):
        self.cfg = cfg or config.load()
        servos = servos if servos is not None else config.load_servos()
        self.joints: dict[Key, Joint] = {}
        for sid, s in servos.items():
            if "min" not in s:
                raise ValueError(f"servo {sid} is not calibrated; run tools.calibrate")
            self.joints[(s["leg"], s["joint"])] = Joint(
                sid, s["leg"], s["joint"], s["min"], s["max"], s["zero"],
                s["direction"], not s.get("disabled", False))
        self.bus = bus or LX16ABus(self.cfg["serial"]["port"], self.cfg["serial"]["baudrate"])
        m = self.cfg.get("motion", {})
        self.max_speed_dps = m.get("max_speed_dps", 30)
        self.min_move_ms = m.get("min_move_ms", 300)
        p = self.cfg.get("power", {})
        self.vin_warn = p.get("servo_vin_warn_mv", 6800)
        self.vin_crit = p.get("servo_vin_crit_mv", 6200)
        self.temp_warn = p.get("servo_temp_warn_c", 55)
        self.temp_crit = p.get("servo_temp_crit_c", 65)
        self.leg_angle = {int(k): v for k, v in self.cfg["legs"]["angle_deg"].items()}
        # Legs whose lift servo is out but which are mechanically locked at
        # standing height: they still carry weight, they just can't lift.
        self.braced = {int(l) for l in self.cfg["legs"].get("braced") or []}
        self.commanded: dict[int, int] = {}  # sid -> last commanded position
        self.swing_rest = {leg: self._swing_rest(leg) for leg in self.legs}

    # ---- info -----------------------------------------------------------
    @property
    def legs(self) -> list[int]:
        return sorted({leg for leg, _ in self.joints})

    def enabled(self) -> list[Joint]:
        return [j for j in self.joints.values() if j.enabled]

    def can_lift(self, leg: int) -> bool:
        return self.joints[(leg, "lift")].enabled

    def can_support(self, leg: int) -> bool:
        """A leg bears weight if its lift servo works or it is braced."""
        return self.can_lift(leg) or leg in self.braced

    def shoulder_xy(self, leg: int) -> tuple[float, float]:
        a = math.radians(self.leg_angle[leg])
        r = self.cfg["geometry_mm"]["center_to_shoulder"]
        return r * math.cos(a), r * math.sin(a)

    def read_angles(self) -> dict[Key, float | None]:
        out = {}
        for key, j in sorted(self.joints.items()):
            try:
                out[key] = j.to_deg(self.bus.read_position(j.sid))
            except LX16AError:
                out[key] = None
        return out

    # ---- motion -----------------------------------------------------------
    def move(self, targets: dict[Key, float], ms: int | None = None) -> int:
        """Synchronised move of several joints to leg-relative angles.

        Duration is never shorter than the speed cap allows. Disabled joints are
        skipped. Returns the move duration in ms (does not wait).
        """
        cmds: list[tuple[Joint, int]] = []
        for key, deg in targets.items():
            j = self.joints[key]
            if not j.enabled:
                continue
            pos, clamped = j.to_pos(deg)
            if clamped:
                lo, hi = j.deg_range
                log.warning("leg %d %s: %.1f deg clamped to calibrated range %.1f..%.1f",
                            j.leg, j.name, deg, lo, hi)
            cmds.append((j, pos))
        if not cmds:
            return 0
        biggest = 0.0
        for j, pos in cmds:
            prev = self.commanded.get(j.sid)
            if prev is None:
                prev = self.bus.read_position(j.sid)
            biggest = max(biggest, abs(pos - prev) * DEG_PER_UNIT)
        dur = max(self.min_move_ms, int(1000 * biggest / self.max_speed_dps))
        if ms is not None:
            dur = max(dur, ms)
        dur = min(dur, 30000)
        for j, pos in cmds:
            self.bus.move_prepare(j.sid, pos, dur)
        self.bus.start_moves()
        for j, pos in cmds:
            self.commanded[j.sid] = pos
        return dur

    STREAM_HARD_MAX_DPS = 90.0   # no streamed motion may ever exceed this

    def stream(self, targets: dict[Key, float], ms: int, cap_dps: float | None = None) -> None:
        """One point of a smooth trajectory: every joint moves to its target in `ms`.

        Unlike move(), there is no minimum duration: callers send points every
        few tens of ms. Targets are clamped to calibrated limits like move().
        Raises ValueError (sending nothing) if any joint would exceed the speed
        cap (`cap_dps`, default the robot's max_speed_dps; never above
        STREAM_HARD_MAX_DPS).
        """
        cap = min(cap_dps or self.max_speed_dps, self.STREAM_HARD_MAX_DPS)
        cmds: list[tuple[Joint, int]] = []
        for key, deg in targets.items():
            j = self.joints[key]
            if j.enabled:
                cmds.append((j, j.to_pos(deg)[0]))
        for j, pos in cmds:
            prev = self.commanded.get(j.sid)
            if prev is None:
                prev = self.bus.read_position(j.sid)
                self.commanded[j.sid] = prev
            rate = abs(pos - prev) * DEG_PER_UNIT * 1000 / max(ms, 1)
            if rate > cap * 1.05 + 1.0:     # small tolerance for position rounding
                raise ValueError(f"leg {j.leg} {j.name}: {rate:.0f} deg/s exceeds cap {cap:.0f}")
        for j, pos in cmds:
            self.bus.move_prepare(j.sid, pos, ms)
        self.bus.start_moves()
        for j, pos in cmds:
            self.commanded[j.sid] = pos

    def move_wait(self, targets: dict[Key, float], ms: int | None = None) -> int:
        dur = self.move(targets, ms)
        time.sleep(dur / 1000 + 0.1)
        return dur

    def freeze(self) -> None:
        """Stop all motion; servos hold where they are (safe on the ground)."""
        self.bus.stop()
        self.commanded.clear()

    def limp(self) -> None:
        """Torque off everywhere. The robot WILL drop if it is standing."""
        self.bus.unload_all()
        self.commanded.clear()

    # ---- poses ----------------------------------------------------------
    def _swing_rest(self, leg: int) -> float:
        """Rest swing angle (deg from radial) that poses and gaits centre on."""
        rest = self.cfg.get("motion", {}).get("swing_rest_deg", 0)
        if rest == "mid":
            lo, hi = self.joints[(leg, "swing")].deg_range
            return (lo + hi) / 2
        if isinstance(rest, dict):
            return float(rest.get(leg, rest.get(str(leg), 0)))
        return float(rest)

    def pose(self, swing: float, lift: float) -> dict[Key, float]:
        """All legs alike. `swing` is relative to each leg's rest angle."""
        t = {}
        for leg in self.legs:
            t[(leg, "swing")] = self.swing_rest[leg] + swing
            t[(leg, "lift")] = lift
        return t

    def named_pose(self, name: str) -> dict[Key, float]:
        p = self.cfg["poses"][name]
        return self.pose(p["swing"], p["lift"])

    # ---- geometry / stability ---------------------------------------------
    def foot_xy(self, leg: int, swing: float, lift: float) -> tuple[float, float]:
        """Foot position (mm, body frame, leg 1 along +x) from leg-relative angles.

        The shin stays vertical, so horizontal reach = thigh * cos(lift).
        """
        g = self.cfg["geometry_mm"]
        a = math.radians(self.leg_angle[leg])
        sx, sy = self.shoulder_xy(leg)
        reach = g["thigh"] * math.cos(math.radians(lift))
        b = a + math.radians(swing)
        return sx + reach * math.cos(b), sy + reach * math.sin(b)

    def foot_drop_mm(self, lift: float) -> float:
        """How far the foot is below the shoulder pivot."""
        g = self.cfg["geometry_mm"]
        return g["shin"] - g["thigh"] * math.sin(math.radians(lift))

    def stability_margin_mm(self, targets: dict[Key, float], support_legs: list[int],
                            com: tuple[float, float] = (0.0, 0.0)) -> float:
        """Distance from the centre of mass to the nearest support-polygon edge.

        Positive = stable (bigger is safer); negative = it would tip over.
        """
        pts = [self.foot_xy(l, targets[(l, "swing")], targets[(l, "lift")])
               for l in support_legs]
        hull = _convex_hull(pts)
        if len(hull) < 3:
            return -math.inf
        cx, cy = com
        margin = math.inf
        for (x1, y1), (x2, y2) in zip(hull, hull[1:] + hull[:1]):
            # counter-clockwise hull: inside is to the left of each edge
            ex, ey = x2 - x1, y2 - y1
            d = (ex * (cy - y1) - ey * (cx - x1)) / math.hypot(ex, ey)
            margin = min(margin, d)
        return margin

    # ---- health ---------------------------------------------------------
    def health(self) -> Health:
        warnings: list[str] = []
        critical = False
        vins, temps = [], []
        for j in self.enabled():
            try:
                v, t = self.bus.read_vin_mv(j.sid), self.bus.read_temp_c(j.sid)
            except LX16AError as e:
                warnings.append(f"servo {j.sid} not answering ({e})")
                critical = True
                continue
            vins.append(v)
            temps.append(t)
            if t >= self.temp_crit:
                warnings.append(f"servo {j.sid} (leg {j.leg} {j.name}) at {t} C: TOO HOT")
                critical = True
            elif t >= self.temp_warn:
                warnings.append(f"servo {j.sid} (leg {j.leg} {j.name}) warm: {t} C")
        vmin = min(vins) if vins else 0
        if vins and vmin < self.vin_crit:
            warnings.append(f"servo supply {vmin / 1000:.2f} V: BROWNOUT / battery low")
            critical = True
        elif vins and vmin < self.vin_warn:
            warnings.append(f"servo supply sagging: {vmin / 1000:.2f} V")
        thr = pi_throttled()
        now = bool(thr and thr & 0x1)
        since = bool(thr and thr & 0x10000)
        if now:
            warnings.append("Pi UNDERVOLTAGE right now (battery USB output too weak?)")
        elif since:
            warnings.append("Pi had an undervoltage event since boot")
        return Health(vmin, max(temps) if temps else 0, now, since, warnings, critical)

    def close(self) -> None:
        self.bus.close()


def _convex_hull(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Monotone chain; returns hull counter-clockwise."""
    pts = sorted(set(pts))
    if len(pts) < 3:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]
