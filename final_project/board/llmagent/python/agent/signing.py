"""HMAC-SHA256 signing of robot skill commands (CONTRACT.md v0.1).

sig = HMAC-SHA256(shared_secret, canonical JSON of every field except "sig"), where canonical =
sorted keys, no spaces. Written here as Python's
    json.dumps(msg, sort_keys=True, separators=(",", ":"))
with the default ensure_ascii=True (non-ASCII becomes \\uXXXX). `ts` is an integer so number
formatting can't differ between the two sides. The secret is the key file's text (UTF-8, surrounding
whitespace stripped), used as-is: not hex-decoded.
"""

import hashlib
import hmac
import json
import os
from pathlib import Path

from . import config as cfg


def canonical(msg):
    body = {k: v for k, v in msg.items() if k != "sig"}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("ascii")


def sign(msg, key):
    return hmac.new(key, canonical(msg), hashlib.sha256).hexdigest()


def verify(msg, key):
    sig = msg.get("sig")
    return isinstance(sig, str) and hmac.compare_digest(sig, sign(msg, key))


def load_key(base=None):
    """The shared secret as bytes, or None. ROBOT_KEY (env) wins over the git-ignored file."""
    env = os.environ.get("ROBOT_KEY", "").strip()
    if env:
        return env.encode("utf-8")
    base = Path(base) if base else Path(__file__).resolve().parent.parent
    p = base / cfg.ROBOT_KEY_FILE
    try:
        k = p.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return k.encode("utf-8") or None
