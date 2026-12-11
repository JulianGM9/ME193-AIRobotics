"""The UNO Q's view of the robot: its heartbeat, telemetry, acks, and the per-step wait.

Everything that arrives from MQTT (paho's thread) only updates fields or drops an ack into the
mailbox of the step waiting for it; nothing here blocks that thread. The worker thread is the
only one that waits (in RobotLink.run_step).
"""

import json
import queue
import threading
import time
import uuid

from . import config as cfg
from .signing import sign

ACK_STATES = ("accepted", "rejected", "started", "done", "error", "stopped")
_ORDER = {"sent": 0, "accepted": 1, "started": 2}


class RobotError(Exception):
    """A robot step failed (rejected, error, stopped, timeout, link lost)."""


class StepCancelled(Exception):
    pass


def _loads(payload):
    if len(payload) > cfg.MAX_PAYLOAD_BYTES:
        return None
    try:
        m = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        return None
    return m if isinstance(m, dict) and m.get("v") == 1 else None


class RobotLink:
    def __init__(self, publish, key=None, clock=time.monotonic, wall=time.time):
        self._publish = publish            # publish(topic, text): the agent's raw publisher
        self.key = key
        self.clock, self.wall = clock, wall
        self._lock = threading.Lock()
        self._hb = None                    # last heartbeat dict
        self._hb_at = None                 # clock() when it arrived
        self._offset = None                # Pi clock - our clock (s), from heartbeat ts
        self._tel = None
        self._tel_at = None
        self._boxes = {}                   # step id -> Queue of ack dicts
        self.counts = {"acks_unknown": 0, "acks_ignored": 0, "bad_messages": 0}
        self.step = None                   # {"id", "skill", "phase"} while a robot step runs

    # ---------- inputs (paho thread) ----------

    def on_heartbeat(self, payload, retained=False):
        """CONTRACT v0.2: the heartbeat is retained. A retained copy (delivered on subscribe) tells
        us the last known state but not that the robot is alive now, so it doesn't count as fresh."""
        m = _loads(payload)
        if m is None:
            self.counts["bad_messages"] += 1
            return
        with self._lock:
            self._hb = m
            if retained or m.get("state") == "offline":
                self._hb_at = None if m.get("state") == "offline" else self._hb_at
                return
            self._hb_at = self.clock()
            ts = m.get("ts")
            if isinstance(ts, (int, float)) and not isinstance(ts, bool):
                self._offset = ts - self.wall()

    def on_telemetry(self, payload):
        m = _loads(payload)
        if m is None:
            self.counts["bad_messages"] += 1
            return
        with self._lock:
            self._tel, self._tel_at = m, self.clock()

    def on_ack(self, payload):
        m = _loads(payload)
        if m is None or m.get("state") not in ACK_STATES or not isinstance(m.get("id"), str):
            self.counts["bad_messages"] += 1
            return
        with self._lock:
            box = self._boxes.get(m["id"])
        if box is None:
            self.counts["acks_unknown"] += 1
        else:
            box.put(m)

    # ---------- reading ----------

    def hb_age(self):
        with self._lock:
            return None if self._hb_at is None else self.clock() - self._hb_at

    def link(self):
        with self._lock:
            offline = (self._hb or {}).get("state") == "offline"
        if offline:
            return "offline"
        age = self.hb_age()
        if age is None:
            return "never"
        if age < cfg.ROBOT_HB_STALE_S:
            return "up"
        return "stale" if age < cfg.ROBOT_HB_DOWN_S else "down"

    def summary(self):
        with self._lock:
            hb = dict(self._hb) if self._hb else {}
            off = self._offset
        age = self.hb_age()
        return {"link": self.link(), "hb_age_s": None if age is None else round(age, 1),
                "state": hb.get("state"), "latched": hb.get("latched"), "reason": hb.get("reason") or None,
                "pose": hb.get("pose"), "dry_run": hb.get("dry_run"),
                "clock_offset_s": None if off is None else round(off, 1),
                "key": self.key is not None, "step": dict(self.step) if self.step else None,
                **{k: v for k, v in self.counts.items() if v}}

    def imu(self):
        """{"yaw","pitch","roll"} from the latest telemetry, or RobotError."""
        with self._lock:
            t, at = self._tel, self._tel_at
        if t is None or self.clock() - at > cfg.TELEMETRY_MAX_AGE_S:
            raise RobotError("no recent robot telemetry (is the robot publishing robot/telemetry?)")
        src = t.get("imu") if isinstance(t.get("imu"), dict) else t
        try:
            return {k: float(src[k]) for k in ("yaw", "pitch", "roll")}
        except (KeyError, TypeError, ValueError):
            raise RobotError("robot telemetry has no yaw/pitch/roll")

    def preflight(self):
        """None if a plan with robot steps may start, else the reason it may not."""
        if self.key is None:
            return "no shared secret on this board (secrets/robot_key or ROBOT_KEY)"
        link = self.link()
        if link != "up":
            if link == "never":
                return "robot not connected (no fresh heartbeat yet)"
            if link == "offline":
                return "robot is offline"
            return f"robot link {link} (no heartbeat for {self.hb_age():.0f} s)"
        with self._lock:
            hb = dict(self._hb or {})
            off = self._offset
        state, why = hb.get("state"), hb.get("reason") or ""
        if state == "fault" or (state == "stopped" and hb.get("latched")):
            return f'robot is {state}{f" ({why})" if why else ""}: send "resume" first'
        if state not in ("idle", "stopped"):           # unlatched "stopped" clears with the next motion skill
            return f"robot is {state}, not idle"
        if off is not None and abs(off) > cfg.ROBOT_CLOCK_MAX_OFFSET_S:
            return f"robot clock is {off:+.0f} s off (it would reject signed commands)"
        return None

    # ---------- sending ----------

    def signed(self, skill, args):
        msg = {"v": 1, "id": str(uuid.uuid4()), "ts": int(self.wall()), "skill": skill, "args": args}
        msg["sig"] = sign(msg, self.key)
        return msg

    def send_unsupervised(self, skill, args=None):
        """Sign and send without waiting (used for "resume")."""
        if self.key is None:
            raise RobotError("no shared secret on this board")
        msg = self.signed(skill, args or {})
        self._publish(cfg.ROBOT_SKILL_TOPIC, json.dumps(msg, separators=(",", ":")))
        return msg["id"]

    def estop(self):
        self._publish(cfg.ROBOT_ESTOP_TOPIC, json.dumps({"v": 1, "ts": int(self.wall()), "from": "unoq"}))

    def run_step(self, skill, args, cancel, on_phase=lambda phase: None):
        """Send one signed skill and wait for done. Returns the done ack's result (dict or None).
        Raises RobotError (the caller has to stop the plan) or StepCancelled (stop pressed)."""
        msg = self.signed(skill.name, args)
        sid = msg["id"]
        box = queue.Queue()
        with self._lock:
            self._boxes[sid] = box
        phase = "sent"
        self.step = {"id": sid, "skill": skill.name, "phase": phase}
        try:
            self._publish(cfg.ROBOT_SKILL_TOPIC, json.dumps(msg, separators=(",", ":")))
            on_phase(phase)
            deadline = self.clock() + cfg.ROBOT_ACCEPT_TIMEOUT_S
            while True:
                if cancel.is_set():
                    raise StepCancelled()
                now = self.clock()
                if now > deadline:
                    self.estop()                # we don't know what the robot is doing: stop it
                    raise RobotError(f"{skill.name}: no '{_next(phase)}' from the robot in time (sent robot estop)")
                age = self.hb_age()
                if phase != "sent" and (age is None or age > cfg.ROBOT_HB_STALE_S):
                    self.estop()
                    raise RobotError(f"{skill.name}: robot heartbeat lost during the step (sent robot estop)")
                try:
                    ack = box.get(timeout=min(0.05, max(0.0, deadline - now)))
                except queue.Empty:
                    continue
                st = ack["state"]
                reason = str(ack.get("reason") or "")[:80]
                if st == "done":
                    return ack.get("result") if isinstance(ack.get("result"), dict) else None
                if st == "rejected":
                    if phase != "sent":         # e.g. a QoS 1 duplicate refused as a replay
                        self.counts["acks_ignored"] += 1
                        continue
                    raise RobotError(f"{skill.name} rejected by robot: {reason or 'no reason given'}")
                if st in ("error", "stopped"):
                    raise RobotError(f"{skill.name} {st} on the robot: {reason or 'no reason given'}")
                if _ORDER[st] <= _ORDER[phase]:  # a repeat or out-of-order ack
                    self.counts["acks_ignored"] += 1
                    continue
                phase = st
                self.step["phase"] = phase
                on_phase(phase)
                limit = skill.max_duration_s            # v0.2: "started" may give this call's own bound
                call = ack.get("max_duration_s")
                if isinstance(call, (int, float)) and not isinstance(call, bool) and 0 < call < limit:
                    limit = call
                deadline = self.clock() + (cfg.ROBOT_START_TIMEOUT_S if phase == "accepted"
                                           else limit + cfg.ROBOT_DONE_MARGIN_S)
        finally:
            with self._lock:
                self._boxes.pop(sid, None)
            self.step = None


def _next(phase):
    return {"sent": "accepted", "accepted": "started", "started": "done"}[phase]
