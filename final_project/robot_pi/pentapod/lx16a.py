"""Minimal driver for Hiwonder/LewanSoul LX-16A serial bus servos.

Protocol summary (115200 8N1, half-duplex):
    0x55 0x55 | ID | LEN | CMD | PARAM... | CHK
    LEN = number of params + 3
    CHK = ~(ID + LEN + CMD + sum(params)) & 0xFF
    ID 254 is broadcast: every servo obeys, and every servo answers reads.

Position units: 0..1000 maps to 0..240 degrees (0.24 deg/unit).
"""

from __future__ import annotations

import struct
import threading
import time
from enum import IntEnum

import serial

BROADCAST_ID = 254
HEADER = b"\x55\x55"
DEG_PER_UNIT = 240.0 / 1000.0


class Cmd(IntEnum):
    MOVE_TIME_WRITE = 1
    MOVE_TIME_READ = 2
    MOVE_TIME_WAIT_WRITE = 7
    MOVE_TIME_WAIT_READ = 8
    MOVE_START = 11
    MOVE_STOP = 12
    ID_WRITE = 13
    ID_READ = 14
    ANGLE_OFFSET_ADJUST = 17
    ANGLE_OFFSET_WRITE = 18
    ANGLE_OFFSET_READ = 19
    ANGLE_LIMIT_WRITE = 20
    ANGLE_LIMIT_READ = 21
    VIN_LIMIT_WRITE = 22
    VIN_LIMIT_READ = 23
    TEMP_MAX_LIMIT_WRITE = 24
    TEMP_MAX_LIMIT_READ = 25
    TEMP_READ = 26
    VIN_READ = 27
    POS_READ = 28
    OR_MOTOR_MODE_WRITE = 29
    OR_MOTOR_MODE_READ = 30
    LOAD_OR_UNLOAD_WRITE = 31
    LOAD_OR_UNLOAD_READ = 32
    LED_CTRL_WRITE = 33
    LED_CTRL_READ = 34
    LED_ERROR_WRITE = 35
    LED_ERROR_READ = 36


class LX16AError(Exception):
    pass


class NoResponse(LX16AError):
    """Nothing came back. Servo absent, unpowered, or wrong ID."""


class BadPacket(LX16AError):
    """Bytes came back but failed framing/checksum.

    On a bus with several servos sharing one ID this is the typical symptom:
    they all answer at once and their replies collide.
    """


def _checksum(body: bytes) -> int:
    return (~sum(body)) & 0xFF


def build_packet(sid: int, cmd: int, params: bytes = b"") -> bytes:
    body = bytes([sid, len(params) + 3, cmd]) + params
    return HEADER + body + bytes([_checksum(body)])


class LX16ABus:
    """One serial bus with any number of LX-16A servos on it."""

    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 0.03):
        self.timeout = timeout
        self._lock = threading.Lock()
        self.ser = serial.Serial(port, baudrate, timeout=0.002)
        self.bad_packets = 0  # running count, useful for diagnosing bus noise

    # ---- context management -------------------------------------------
    def close(self) -> None:
        self.ser.close()

    def __enter__(self) -> "LX16ABus":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---- raw I/O ----------------------------------------------------------
    def write(self, sid: int, cmd: int, params: bytes = b"") -> None:
        """Send a command that expects no reply."""
        pkt = build_packet(sid, cmd, params)
        with self._lock:
            self.ser.reset_input_buffer()
            self.ser.write(pkt)
            self.ser.flush()
            # Give the bus a moment so back-to-back writes don't run together.
            time.sleep(0.001)

    def query(self, sid: int, cmd: int, nbytes: int, params: bytes = b"",
              timeout: float | None = None) -> tuple[int, bytes]:
        """Send a read command and return (responding_id, reply_params)."""
        pkt = build_packet(sid, cmd, params)
        with self._lock:
            self.ser.reset_input_buffer()
            self.ser.write(pkt)
            self.ser.flush()
            return self._read_reply(sid, cmd, nbytes, timeout or self.timeout)

    def _read_reply(self, sid: int, cmd: int, nbytes: int,
                    timeout: float) -> tuple[int, bytes]:
        expected_len = nbytes + 3
        buf = bytearray()
        saw_garbage = False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            chunk = self.ser.read(self.ser.in_waiting or 1)
            if chunk:
                buf += chunk
            # Parse as many complete packets as the buffer holds.
            while True:
                i = buf.find(HEADER)
                if i < 0:
                    if len(buf) > 1:
                        saw_garbage = True
                        del buf[:-1]  # keep a possible lone 0x55
                    break
                if i > 0:
                    saw_garbage = True
                    del buf[:i]
                if len(buf) < 4:
                    break
                length = buf[3]
                if length < 3 or length > 10:
                    saw_garbage = True
                    del buf[:1]
                    continue
                total = length + 3
                if len(buf) < total:
                    break
                pkt = bytes(buf[:total])
                del buf[:total]
                body, chk = pkt[2:-1], pkt[-1]
                if _checksum(body) != chk:
                    saw_garbage = True
                    self.bad_packets += 1
                    continue
                rid, rlen, rcmd = body[0], body[1], body[2]
                # The BusLinker may echo our own request back; skip it.
                if rcmd == cmd and rlen == expected_len and (
                        sid == BROADCAST_ID or rid == sid):
                    return rid, body[3:]
        if saw_garbage:
            raise BadPacket(f"id {sid} cmd {Cmd(cmd).name}: corrupted reply "
                            "(possible duplicate IDs or wiring/power noise)")
        raise NoResponse(f"id {sid} cmd {Cmd(cmd).name}: no reply")

    # ---- reads ------------------------------------------------------------
    def read_id(self, sid: int = BROADCAST_ID, timeout: float | None = None) -> int:
        """With sid=254 and exactly one servo on the bus, returns its real ID."""
        rid, p = self.query(sid, Cmd.ID_READ, 1, timeout=timeout)
        return p[0]

    def ping(self, sid: int) -> bool:
        try:
            self.read_id(sid)
            return True
        except NoResponse:
            return False

    def scan(self, ids=range(254), timeout: float = 0.012,
             retries: int = 1) -> tuple[list[int], list[int]]:
        """Probe IDs. Returns (clean_responders, garbled_responders).

        Garbled usually means several servos share that ID.
        """
        ok, garbled = [], []
        for sid in ids:
            for _ in range(retries + 1):
                try:
                    self.read_id(sid, timeout=timeout)
                    ok.append(sid)
                    break
                except BadPacket:
                    garbled.append(sid)
                    break
                except NoResponse:
                    continue
        return ok, garbled

    def read_position(self, sid: int) -> int:
        _, p = self.query(sid, Cmd.POS_READ, 2)
        return struct.unpack("<h", p)[0]

    def read_vin_mv(self, sid: int) -> int:
        _, p = self.query(sid, Cmd.VIN_READ, 2)
        return struct.unpack("<H", p)[0]

    def read_temp_c(self, sid: int) -> int:
        _, p = self.query(sid, Cmd.TEMP_READ, 1)
        return p[0]

    def read_angle_limits(self, sid: int) -> tuple[int, int]:
        _, p = self.query(sid, Cmd.ANGLE_LIMIT_READ, 4)
        return struct.unpack("<HH", p)

    def read_vin_limits_mv(self, sid: int) -> tuple[int, int]:
        _, p = self.query(sid, Cmd.VIN_LIMIT_READ, 4)
        return struct.unpack("<HH", p)

    def read_temp_limit_c(self, sid: int) -> int:
        _, p = self.query(sid, Cmd.TEMP_MAX_LIMIT_READ, 1)
        return p[0]

    def read_angle_offset(self, sid: int) -> int:
        _, p = self.query(sid, Cmd.ANGLE_OFFSET_READ, 1)
        return struct.unpack("<b", p)[0]

    def read_torque_enabled(self, sid: int) -> bool:
        _, p = self.query(sid, Cmd.LOAD_OR_UNLOAD_READ, 1)
        return bool(p[0])

    def read_motor_mode(self, sid: int) -> tuple[int, int]:
        """Returns (mode, speed). mode 0 = servo (position) mode, 1 = motor mode."""
        _, p = self.query(sid, Cmd.OR_MOTOR_MODE_READ, 4)
        mode, _null, speed = struct.unpack("<BBh", p)
        return mode, speed

    def read_led_error(self, sid: int) -> int:
        _, p = self.query(sid, Cmd.LED_ERROR_READ, 1)
        return p[0]

    # ---- writes (used from Phase 2 on) -----------------------------------
    def move(self, sid: int, position: int, time_ms: int) -> None:
        """Move to position (0..1000) over time_ms. No limit checking here --
        the motion layer is responsible for clamping to calibrated limits."""
        if not 0 <= position <= 1000:
            raise ValueError(f"position {position} outside 0..1000")
        if not 0 <= time_ms <= 30000:
            raise ValueError(f"time {time_ms} outside 0..30000 ms")
        self.write(sid, Cmd.MOVE_TIME_WRITE, struct.pack("<HH", position, time_ms))

    def move_prepare(self, sid: int, position: int, time_ms: int) -> None:
        """Stage a move without starting it; call start_moves() to fire."""
        if not 0 <= position <= 1000:
            raise ValueError(f"position {position} outside 0..1000")
        if not 0 <= time_ms <= 30000:
            raise ValueError(f"time {time_ms} outside 0..30000 ms")
        self.write(sid, Cmd.MOVE_TIME_WAIT_WRITE, struct.pack("<HH", position, time_ms))

    def start_moves(self, sid: int = BROADCAST_ID) -> None:
        self.write(sid, Cmd.MOVE_START)

    def stop(self, sid: int = BROADCAST_ID) -> None:
        self.write(sid, Cmd.MOVE_STOP)

    def set_torque(self, sid: int, enabled: bool) -> None:
        self.write(sid, Cmd.LOAD_OR_UNLOAD_WRITE, bytes([1 if enabled else 0]))

    def unload_all(self) -> None:
        """Emergency limp: broadcast torque-off, sent a few times for safety."""
        for _ in range(3):
            self.set_torque(BROADCAST_ID, False)
            time.sleep(0.005)

    def set_id(self, old_id: int, new_id: int) -> None:
        if not 0 <= new_id <= 253:
            raise ValueError("new ID must be 0..253")
        self.write(old_id, Cmd.ID_WRITE, bytes([new_id]))

    def set_angle_limits(self, sid: int, lo: int, hi: int) -> None:
        if not 0 <= lo < hi <= 1000:
            raise ValueError(f"bad limits {lo}..{hi}")
        self.write(sid, Cmd.ANGLE_LIMIT_WRITE, struct.pack("<HH", lo, hi))

    def set_led(self, sid: int, on: bool) -> None:
        # Register is inverted: 0 = LED on, 1 = LED off.
        self.write(sid, Cmd.LED_CTRL_WRITE, bytes([0 if on else 1]))
