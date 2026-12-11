"""The one shared record of what the agent is doing.

Every thread writes through `update()` and /status reads `snapshot()`. Both take the lock
only for a moment, and nothing slow (inference, Bridge calls, MQTT) ever happens while it's
held, so a status request is never blocked by work in progress.
"""

import threading
import time


class State:
    def __init__(self, on_change=None):
        self._lock = threading.Lock()
        self._on_change = on_change
        self.started = time.time()
        self._d = {
            "state": "starting",        # idle | thinking | executing:<skill> | stopped
            "job": None,                # {"id", "cmd", "received"}
            "last_cmd": None,
            "last_result": None,        # {"job", "ok", "detail", "ms"}
            "last_error": None,
            "planner": "keyword",       # Stage 1; becomes the model's name in Stage 2
            "model": {"loaded": False},
            "mqtt": False,
            "mcu": None,                # None = not checked yet, True/False after a Bridge call
            "queue": 0,
            "counts": {"received": 0, "rejected": 0, "done": 0, "failed": 0, "estops": 0},
        }

    def update(self, notify=True, **fields):
        with self._lock:
            changed = False
            for k, v in fields.items():
                if self._d.get(k) != v:
                    self._d[k] = v
                    changed = True
        if changed and notify and self._on_change:
            self._on_change()

    def count(self, key):
        with self._lock:
            self._d["counts"][key] += 1

    def get(self, key):
        with self._lock:
            return self._d[key]

    def snapshot(self):
        with self._lock:
            d = {k: (dict(v) if isinstance(v, dict) else v) for k, v in self._d.items()}
        d["online"] = True
        d["uptime_s"] = round(time.time() - self.started, 1)
        d["t"] = round(time.time(), 3)
        return d
