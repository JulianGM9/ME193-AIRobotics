"""Simulated LX-16A bus for dry-run: same methods as LX16ABus, no serial port.

Moves interpolate in real time so durations and stop latency look realistic.
Every motion command is logged so the joint targets can be inspected.
"""

from __future__ import annotations

import logging
import os
import threading
import time

log = logging.getLogger("skillserver.fakebus")


class FakeBus:
    def __init__(self, servos: dict[int, dict]):
        self._lock = threading.Lock()
        # Start every joint at its calibrated zero, torque off (as after power-up).
        self._pos = {sid: float(s.get("zero", 500)) for sid, s in servos.items()}
        self._from = dict(self._pos)
        self._to = dict(self._pos)
        self._t0 = {sid: 0.0 for sid in servos}
        self._dur = {sid: 0.0 for sid in servos}
        self._staged: dict[int, tuple[int, int]] = {}
        self._torque = {sid: False for sid in servos}
        self.vin_mv = int(os.environ.get("ROCKY_FAKE_VIN_MV", "7700"))
        self.temp_c = int(os.environ.get("ROCKY_FAKE_TEMP_C", "30"))
        self.bad_packets = 0

    def _now_pos(self, sid: int) -> float:
        d = self._dur[sid]
        if d <= 0:
            return self._to[sid]
        f = min(1.0, (time.monotonic() - self._t0[sid]) / d)
        return self._from[sid] + f * (self._to[sid] - self._from[sid])

    # reads
    def read_position(self, sid: int) -> int:
        with self._lock:
            return round(self._now_pos(sid))

    def read_vin_mv(self, sid: int) -> int:
        return self.vin_mv

    def read_temp_c(self, sid: int) -> int:
        return self.temp_c

    def read_torque_enabled(self, sid: int) -> bool:
        return self._torque[sid]

    def ping(self, sid: int) -> bool:
        return sid in self._pos

    # writes
    def move_prepare(self, sid: int, position: int, time_ms: int) -> None:
        self._staged[sid] = (position, time_ms)

    def start_moves(self, sid: int = 254) -> None:
        with self._lock:
            now = time.monotonic()
            for s, (pos, ms) in self._staged.items():
                self._from[s] = self._now_pos(s)
                self._to[s], self._t0[s], self._dur[s] = float(pos), now, ms / 1000
                self._torque[s] = True
            if self._staged:
                log.info("DRY-RUN move %s", {s: p for s, (p, _) in self._staged.items()})
            self._staged.clear()

    def move(self, sid: int, position: int, time_ms: int) -> None:
        self.move_prepare(sid, position, time_ms)
        self.start_moves()

    def stop(self, sid: int = 254) -> None:
        with self._lock:
            for s in self._pos:
                p = self._now_pos(s)
                self._from[s] = self._to[s] = p
                self._dur[s] = 0.0
        log.info("DRY-RUN stop (hold)")

    def set_torque(self, sid: int, enabled: bool) -> None:
        for s in (self._torque if sid == 254 else [sid]):
            self._torque[s] = enabled
        if not enabled:
            self.stop()

    def unload_all(self) -> None:
        self.set_torque(254, False)
        log.info("DRY-RUN unload_all (limp)")

    def close(self) -> None:
        pass
