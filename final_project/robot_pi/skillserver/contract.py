"""Wire format, signing and replay protection: SHARED CONTRACT v0.2 (see CONTRACT.md).

Signed messages (robot/skill, robot/brain_heartbeat) are flat JSON objects with
"v":1 and a "sig" field:

    sig = HMAC-SHA256(key, json.dumps(msg_without_sig, sort_keys=True, separators=(",",":")))

with Python's default ensure_ascii=True. The receiver re-serialises the parsed
message the same way and compares with hmac.compare_digest. A skill command is

    {"v":1, "id":"<uuid4>", "ts":<int unix s>, "skill":"<name>", "args":{...}, "sig":"<hex>"}
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import threading
import time
import uuid
from pathlib import Path

V = 1
ACK_STATES = ("accepted", "rejected", "started", "done", "error", "stopped")
SKILL_FIELDS = {"v", "id", "ts", "skill", "args", "sig"}
# A running skill ended for one of these reasons gets ack state "stopped"; anything
# else that ends it early is "error" (contract v0.2, Ack table).
STOPPED_REASONS = {"stop", "estop", "brain_offline", "disconnected"}
MAX_PAYLOAD_BYTES = 2048


class Reject(Exception):
    """A command refused before or during execution. `code` goes in the ack's reason."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


class Topics:
    def __init__(self, prefix: str):
        r = prefix.rstrip("/") + "/robot/"
        self.skill = r + "skill"
        self.ack = r + "ack"
        self.heartbeat = r + "heartbeat"
        self.skills = r + "skills"
        self.estop = r + "estop"
        self.brain_heartbeat = r + "brain_heartbeat"
        self.telemetry = r + "telemetry"


# ---- keys -------------------------------------------------------------------
def load_key(path: str) -> bytes:
    p = Path(os.path.expanduser(path))
    key = p.read_text().strip()
    if len(key) < 32:
        raise ValueError(f"key in {p} is too short")
    if p.stat().st_mode & 0o077:
        raise PermissionError(f"{p} is readable by others; chmod 600 it")
    return key.encode()


def create_key(path: str) -> Path:
    p = Path(os.path.expanduser(path))
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(secrets.token_hex(32) + "\n")
    return p


# ---- signing ------------------------------------------------------------------
def canonical(msg: dict) -> str:
    return json.dumps({k: v for k, v in msg.items() if k != "sig"},
                      sort_keys=True, separators=(",", ":"))


def sign(key: bytes, msg: dict) -> str:
    return hmac.new(key, canonical(msg).encode("utf-8"), hashlib.sha256).hexdigest()


def make_signed(key: bytes, fields: dict) -> bytes:
    """Build a signed v1 message. Used by the test publisher; also the reference
    implementation matching the UNO Q side."""
    msg = {"v": V, **fields}
    msg["sig"] = sign(key, msg)
    return json.dumps(msg).encode()


def make_skill(key: bytes, skill: str, args: dict | None = None, *, id: str | None = None,
               ts: int | float | None = None) -> bytes:
    return make_signed(key, {"id": id or str(uuid.uuid4()),
                             "ts": int(time.time()) if ts is None else ts,
                             "skill": skill, "args": args or {}})


def make_brain_heartbeat(key: bytes) -> bytes:
    return make_signed(key, {"ts": int(time.time())})


def peek_id(payload: bytes) -> str | None:
    """Best-effort id for acking a message we are about to reject."""
    try:
        i = json.loads(payload).get("id")
        return i if isinstance(i, str) and 0 < len(i) <= 64 else None
    except Exception:  # noqa: BLE001
        return None


class Verifier:
    def __init__(self, key: bytes, ts_window_s: float = 10, replay_ttl_s: float = 600,
                 max_payload_bytes: int = MAX_PAYLOAD_BYTES):
        self.key = key
        self.window = ts_window_s
        self.ttl = max(replay_ttl_s, 2 * ts_window_s)
        self.max_bytes = max_payload_bytes
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def _open(self, payload: bytes) -> dict:
        """Check size, shape, version and signature; return the message."""
        if len(payload) > self.max_bytes:
            raise Reject("bad_format", f"payload over {self.max_bytes} bytes")
        try:
            msg = json.loads(payload)
        except (ValueError, UnicodeDecodeError):
            raise Reject("bad_format", "not JSON") from None
        if not isinstance(msg, dict):
            raise Reject("bad_format", "not a JSON object")
        if not isinstance(msg.get("sig"), str):
            raise Reject("bad_sig", "missing sig")
        if not hmac.compare_digest(sign(self.key, msg), msg["sig"].lower()):
            raise Reject("bad_sig", "signature mismatch")
        if msg.get("v") != V:
            raise Reject("bad_format", f"v must be {V}")
        return msg

    def _fresh(self, ts) -> None:
        if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(ts):
            raise Reject("bad_format", "ts must be a number")
        skew = time.time() - ts
        if abs(skew) > self.window:
            raise Reject("expired", f"ts is {skew:+.1f} s off (window {self.window} s)")

    def verify_skill(self, payload: bytes) -> dict:
        msg = self._open(payload)
        extra = set(msg) - SKILL_FIELDS
        if extra:
            raise Reject("bad_format", f"unknown fields {sorted(extra)}")
        cid = msg.get("id")
        if not isinstance(cid, str) or not 0 < len(cid) <= 64:
            raise Reject("bad_format", "id must be a 1-64 char string")
        self._fresh(msg.get("ts"))
        now = time.time()
        with self._lock:   # record the id before checking args (contract v0.2)
            for k in [k for k, t in self._seen.items() if now - t > self.ttl]:
                del self._seen[k]
            if cid in self._seen:
                raise Reject("replay", f"id {cid} already used")
            self._seen[cid] = now
        if not isinstance(msg.get("skill"), str):
            raise Reject("bad_format", "skill must be a string")
        args = msg.get("args", {})
        if not isinstance(args, dict):
            raise Reject("bad_args", "args must be an object")
        return {"id": cid, "ts": msg["ts"], "skill": msg["skill"], "args": args}

    def verify_heartbeat(self, payload: bytes) -> dict:
        msg = self._open(payload)
        self._fresh(msg.get("ts"))
        return msg
