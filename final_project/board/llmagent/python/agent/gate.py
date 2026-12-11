"""First stop for every MQTT message: decides what happens to it before any planning.

Runs in paho's network thread, so it must be fast and must never wait on the planner.
Order matters: stop is checked before the rate limit, so a flood can't block an e-stop.

Decisions:
  ("ignore", why)      our own publication echoed back, or a duplicate
  ("reject", why)      too long, not text, empty, rate-limited, queue full
  ("estop", None)      "stop" / "estop" / "e-stop" / "halt" (the whole message, any case)
  ("status", None)     "/status"
  ("resume", None)     "resume" (the whole message, any case): a signed resume to the robot
  ("command", text)    goes to the job queue
"""

import collections
import hashlib
import re
import threading
import time

from . import config as cfg

STOP_RE = re.compile(r"^\s*/?(?:stop|e-?stop|halt|emergency stop)\s*[.!]*\s*$", re.I)
STATUS_RE = re.compile(r"^\s*/status\s*$", re.I)
RESUME_RE = re.compile(r"^\s*/?resume\s*[.!]*\s*$", re.I)
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _key(topic, payload):
    return hashlib.sha1(topic.encode() + b"\0" + payload).hexdigest()


class Gate:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._tokens = float(cfg.RATE_BURST)
        self._last_refill = clock()
        self._recent = collections.OrderedDict()    # command text -> time seen
        self._own = collections.OrderedDict()       # hash of (topic, payload) we published -> time
        self._last_status = -1e9
        self._last_resume = -1e9

    def note_published(self, topic, payload):
        """Remember our own publications so they're ignored if the broker sends them back
        (second guard behind MQTT v5 noLocal)."""
        with self._lock:
            k = _key(topic, payload)
            self._own.pop(k, None)              # keep the dict in time order for _expire
            self._own[k] = self.clock()
            self._expire(self._own, cfg.ECHO_WINDOW_S)

    def _expire(self, d, window):
        now = self.clock()
        while d and now - next(iter(d.values())) > window:
            d.popitem(last=False)

    def _take_token(self):
        now = self.clock()
        self._tokens = min(cfg.RATE_BURST, self._tokens + (now - self._last_refill) / cfg.RATE_REFILL_S)
        self._last_refill = now
        if self._tokens >= 1:
            self._tokens -= 1
            return True
        return False

    def check(self, topic, payload, queue_len):
        with self._lock:
            self._expire(self._own, cfg.ECHO_WINDOW_S)
            if _key(topic, payload) in self._own:
                return "ignore", "own message"
            if len(payload) > cfg.MAX_MSG_BYTES:
                return "reject", f"message longer than {cfg.MAX_MSG_BYTES} bytes ({len(payload)})"
            try:
                text = payload.decode("utf-8")
            except UnicodeDecodeError:
                return "reject", "message is not UTF-8 text"
            text = CONTROL_RE.sub(" ", text).strip()
            if not text:
                return "reject", "empty message"
            if STOP_RE.match(text):
                return "estop", None
            if STATUS_RE.match(text):
                now = self.clock()
                if now - self._last_status < cfg.STATUS_MIN_INTERVAL_S:
                    return "ignore", "status requested too often"
                self._last_status = now
                return "status", None
            if RESUME_RE.match(text):                  # its own limit, so it never uses up a command's turn
                now = self.clock()
                if now - self._last_resume < cfg.RESUME_MIN_INTERVAL_S:
                    return "ignore", "resume sent too often"
                self._last_resume = now
                return "resume", None
            self._expire(self._recent, cfg.DUPLICATE_WINDOW_S)
            if text in self._recent:
                return "ignore", "duplicate within 10 s"
            if queue_len >= cfg.QUEUE_MAX:
                return "reject", "busy: queue full"
            if not self._take_token():
                return "reject", "rate limited"
            self._recent[text] = self.clock()
            return "command", text
