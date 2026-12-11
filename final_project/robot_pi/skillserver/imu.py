"""Optional MPU-6050 IMU on I2C: yaw/pitch/roll + tip-over detection.

If the I2C bus or the chip is missing, open_imu() returns None and the rest of
the server runs without it (IMU skills answer "no_imu").

The MPU-6050 has no magnetometer, so yaw is integrated gyro: RELATIVE to the
heading at startup, and it drifts (typically a few deg/min). Pitch and roll use
a complementary filter (gyro + gravity) and do not drift.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time

log = logging.getLogger("skillserver.imu")

PWR_MGMT_1, SMPLRT_DIV, CONFIG, GYRO_CONFIG, ACCEL_CONFIG = 0x6B, 0x19, 0x1A, 0x1B, 0x1C
ACCEL_XOUT_H, WHO_AM_I = 0x3B, 0x75
ACC_LSB_PER_G, GYRO_LSB_PER_DPS = 16384.0, 131.0  # +/-2 g, +/-250 dps
ALPHA = 0.98  # complementary filter: weight on the gyro


def _s16(hi: int, lo: int) -> int:
    v = (hi << 8) | lo
    return v - 65536 if v & 0x8000 else v


class MPU6050:
    def __init__(self, cfg: dict, on_tilt, on_sample=None):
        from smbus2 import SMBus  # only needed when an IMU is present
        self.addr = int(cfg.get("address", 0x68))
        self.bus = SMBus(int(cfg.get("bus", 1)))
        self.rate = float(cfg.get("rate_hz", 50))
        self.bias_n = int(cfg.get("gyro_bias_samples", 100))
        self.warn_deg = float(cfg.get("tilt_warn_deg", 12))
        self.trip_deg = float(cfg.get("tilt_trip_deg", 20))
        self.trip_s = float(cfg.get("tilt_trip_ms", 200)) / 1000
        self.on_tilt, self.on_sample = on_tilt, on_sample
        self.who = self.bus.read_byte_data(self.addr, WHO_AM_I)
        self.bus.write_byte_data(self.addr, PWR_MGMT_1, 0x01)   # wake, PLL on gyro X
        time.sleep(0.1)
        self.bus.write_byte_data(self.addr, SMPLRT_DIV, 0x07)   # 1 kHz / 8
        self.bus.write_byte_data(self.addr, CONFIG, 0x03)       # DLPF ~44 Hz
        self.bus.write_byte_data(self.addr, GYRO_CONFIG, 0x00)
        self.bus.write_byte_data(self.addr, ACCEL_CONFIG, 0x00)
        self._lock = threading.Lock()
        self.yaw = self.pitch = self.roll = 0.0
        self.base_pitch = self.base_roll = 0.0
        self.gbias = (0.0, 0.0, 0.0)
        self.tilt = 0.0
        self.tilt_warning = False
        self.errors = 0
        self.last_ts = 0.0
        self._over_since: float | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="imu", daemon=True)

    def _read(self):
        d = self.bus.read_i2c_block_data(self.addr, ACCEL_XOUT_H, 14)
        ax, ay, az = (_s16(d[i], d[i + 1]) / ACC_LSB_PER_G for i in (0, 2, 4))
        gx, gy, gz = (_s16(d[i], d[i + 1]) / GYRO_LSB_PER_DPS for i in (8, 10, 12))
        return ax, ay, az, gx, gy, gz

    @staticmethod
    def _acc_angles(ax, ay, az):
        roll = math.degrees(math.atan2(ay, az))
        pitch = math.degrees(math.atan2(-ax, math.hypot(ay, az)))
        return pitch, roll

    def calibrate(self) -> None:
        """Robot must be still: measure gyro bias and the 'level' baseline."""
        n, sx, sy, sz, sp, sr = 0, 0.0, 0.0, 0.0, 0.0, 0.0
        for _ in range(self.bias_n):
            ax, ay, az, gx, gy, gz = self._read()
            p, r = self._acc_angles(ax, ay, az)
            sx, sy, sz, sp, sr, n = sx + gx, sy + gy, sz + gz, sp + p, sr + r, n + 1
            time.sleep(1 / self.rate)
        self.gbias = (sx / n, sy / n, sz / n)
        with self._lock:
            self.pitch, self.roll = sp / n, sr / n
            self.base_pitch, self.base_roll = self.pitch, self.roll
            self.yaw = 0.0
        log.info("IMU calibrated: gyro bias %s dps, level pitch %.1f roll %.1f",
                 tuple(round(b, 2) for b in self.gbias), self.pitch, self.roll)

    def start(self) -> None:
        self.calibrate()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        period = 1 / self.rate
        last = time.monotonic()
        while not self._stop.is_set():
            t = time.monotonic()
            try:
                ax, ay, az, gx, gy, gz = self._read()
            except OSError as e:
                self.errors += 1
                if self.errors % 50 == 1:
                    log.warning("IMU read error (%d so far): %s", self.errors, e)
                time.sleep(period)
                continue
            dt, last = t - last, t
            gx, gy, gz = gx - self.gbias[0], gy - self.gbias[1], gz - self.gbias[2]
            ap, ar = self._acc_angles(ax, ay, az)
            with self._lock:
                self.roll = ALPHA * (self.roll + gx * dt) + (1 - ALPHA) * ar
                self.pitch = ALPHA * (self.pitch + gy * dt) + (1 - ALPHA) * ap
                self.yaw = (self.yaw + gz * dt + 180) % 360 - 180
                self.tilt = math.hypot(self.pitch - self.base_pitch, self.roll - self.base_roll)
                self.tilt_warning = self.tilt > self.warn_deg
                self.last_ts = time.time()
            if self.tilt > self.trip_deg:
                self._over_since = self._over_since or t
                if t - self._over_since >= self.trip_s:
                    self.on_tilt(self.tilt)
                    self._over_since = None
            else:
                self._over_since = None
            if self.on_sample:
                self.on_sample()
            time.sleep(max(0.0, period - (time.monotonic() - t)))

    def reading(self) -> dict:
        with self._lock:
            return {"v": 1, "ts": self.last_ts, "yaw": round(self.yaw, 1),
                    "pitch": round(self.pitch - self.base_pitch, 1),
                    "roll": round(self.roll - self.base_roll, 1),
                    "tilt": round(self.tilt, 1), "tilt_warning": self.tilt_warning,
                    "yaw_is_relative": True, "imu_model": "mpu6050"}


def open_imu(cfg: dict, on_tilt, on_sample=None) -> MPU6050 | None:
    if not cfg.get("enabled", True):
        log.info("IMU disabled in config")
        return None
    dev = f"/dev/i2c-{int(cfg.get('bus', 1))}"
    if not os.path.exists(dev):
        log.warning("no IMU: %s missing (enable I2C: dtparam=i2c_arm=on)", dev)
        return None
    try:
        imu = MPU6050(cfg, on_tilt, on_sample)
    except (OSError, ImportError) as e:
        log.warning("no IMU: MPU-6050 not found at 0x%02x on %s (%s)",
                    int(cfg.get("address", 0x68)), dev, e)
        return None
    if imu.who not in (0x68, 0x70, 0x72, 0x98):
        log.warning("IMU WHO_AM_I=0x%02x (expected 0x68); continuing (likely a clone)", imu.who)
    imu.start()
    return imu
