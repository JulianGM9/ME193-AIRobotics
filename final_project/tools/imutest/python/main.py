"""Prints what the sketch reports: I2C scan, chip IDs, readings (see the app logs)."""
import time
from arduino.app_utils import App, Bridge

Bridge.provide("report", lambda line: print(f"[imu] {line}", flush=True))
App.run(user_loop=lambda: time.sleep(1))
