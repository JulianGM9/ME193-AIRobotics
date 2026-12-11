"""A fake robot (the Pi side of CONTRACT.md v0.2) for testing the UNO Q without the real robot.

    ME193_BASE=Julian-test ../.venv/bin/python tools/mock_robot.py            # healthy robot
    ../.venv/bin/python tools/mock_robot.py --mode error_mid                  # fail halfway through
    ../.venv/bin/python tools/mock_robot.py --speed 0.2                       # skills 5x faster

It always runs on the TEST base ME193/q/Julian-test (CONTRACT v0.2) and refuses the real one,
so it can never be confused with the real Pi. Deploy the board with `sh scripts/deploy.sh --test`
so the UNO Q uses the same base.

Behaves like the Pi is supposed to:
  - manifest (retained): get_state, read_imu (motion false) + mock-only walk/wave (motion true);
  - heartbeat every 1 s (retained, last will "offline"), telemetry ~10 Hz (here: 1 Hz);
  - checks every skill: signature, ts within 10 s, id not seen (a duplicate of an accepted id is
    ignored silently), args within its own limits;
  - signed brain heartbeat required: none valid for 3 s -> motion refused (brain_offline), and a
    running skill is stopped (unlatched);
  - robot/estop -> stopped, latched, until a signed resume; stop skill -> stopped, unlatched;
  - starts stopped, unlatched (the next motion skill clears it).

Modes (--mode): ok | reject (every motion skill rejected wrong_pose) | error_mid (error "fault"
halfway) | silent (never finishes) | dead (silent after --dead-after s) | slow (done 10 s late) |
bad_sig (everything rejected bad_sig) | dup_ack (every ack twice) | no_manifest.

MockRobot has no MQTT code, so the tests drive the same implementation in memory.
The shared secret: ROBOT_KEY or board/llmagent/python/secrets/robot_key, as on the UNO Q.
"""

import argparse
import json
import math
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "board" / "llmagent" / "python"))

from agent import config as cfg                     # noqa: E402
from agent.signing import load_key, verify          # noqa: E402

DEFAULT_MANIFEST = {"v": 1, "version": "0.2.0-mock",
                    "robot": {"name": "mock", "legs": 5, "dry_run": True, "imu": "mock"},
                    "skills": [
    {"name": "get_state", "description": "Report the robot's full state", "args": {},
     "max_duration_s": 1, "motion": False},
    {"name": "read_imu", "description": "Read the IMU", "args": {}, "max_duration_s": 1, "motion": False},
    {"name": "walk", "description": "Walk in a direction for N steps",
     "args": {"direction": {"type": "enum", "values": ["forward", "backward"]},
              "steps": {"type": "int", "min": 1, "max": 10},
              "speed": {"type": "enum", "values": ["slow", "normal"], "default": "normal"}},
     "max_duration_s": 20, "motion": True},
    {"name": "wave", "description": "Wave one leg",
     "args": {"leg": {"type": "enum", "values": ["front", "left", "right"]},
              "times": {"type": "int", "min": 1, "max": 5, "default": 1}},
     "max_duration_s": 10, "motion": True},
]}
MODES = ("ok", "reject", "error_mid", "silent", "dead", "slow", "bad_sig", "dup_ack", "no_manifest")


def run_time(skill, args):
    """How long a skill 'takes' at speed 1 (seconds)."""
    if skill == "walk":
        return args.get("steps", 1) * (1.5 if args.get("speed") == "slow" else 1.0)
    if skill == "wave":
        return args.get("times", 1) * 1.0
    return 1.0


class MockRobot:
    def __init__(self, publish, key, manifest=None, mode="ok", speed=1.0, start_idle=False,
                 dead_after=5.0, clock=time.time, base=None):
        self.publish = publish                      # publish(topic, text, retain)
        self.key = key
        self.base = base or cfg.ROBOT_BASE
        self.manifest = manifest or DEFAULT_MANIFEST
        self.skills = {s["name"]: s for s in self.manifest["skills"]}
        self.mode, self.speed, self.dead_after, self.clock = mode, speed, dead_after, clock
        self.state = "idle" if start_idle else "stopped"
        self.latched, self.reason = False, "" if start_idle else "startup"
        self.current = None                         # (id, skill) while executing
        self.seen = {}                              # id -> "accepted" | "rejected"
        self.log = []                               # (time, event) for tests and the console
        self._lock = threading.Lock()
        self._stop = threading.Event()              # set to abort the running skill
        self._closed = threading.Event()
        self._last_brain = None
        self._t0 = clock()
        self.yaw = 0.0

    def topic(self, sub):
        return f"{self.base}/{sub}"

    # ---------- lifecycle ----------

    def start(self, heartbeat=True):
        if self.mode == "no_manifest":
            self.publish(self.topic("skills"), "", True)
        else:
            self.publish(self.topic("skills"), json.dumps(self.manifest), True)
        if heartbeat:
            threading.Thread(target=self._beat, daemon=True).start()
            threading.Thread(target=self._watchdog, daemon=True).start()

    def close(self):
        self._closed.set()
        self._stop.set()

    def dead(self):
        return self.mode == "dead" and self.clock() - self._t0 > self.dead_after

    def _beat(self):
        while not self._closed.wait(1.0):
            self.heartbeat()

    def brain_online(self):
        return self._last_brain is not None and self.clock() - self._last_brain <= 3.0

    def heartbeat(self):
        if self.dead():
            return
        cur = self.current
        self.publish(self.topic("heartbeat"), json.dumps(
            {"v": 1, "ts": int(self.clock()), "state": self.state, "latched": self.latched, "reason": self.reason,
             "skill": cur[1] if cur else None, "id": cur[0] if cur else None, "pose": "stand",
             "battery_v": None, "brain_online": self.brain_online(), "dry_run": True, "mock": True}), True)
        self.publish(self.topic("telemetry"), json.dumps(
            {"v": 1, "ts": int(self.clock()), "yaw": round(self.yaw, 1), "pitch": 1.5, "roll": -0.8,
             "tilt": 1.7, "tilt_warning": False, "yaw_is_relative": True, "imu_model": "mock"}), False)

    def _watchdog(self):
        while not self._closed.wait(0.1):
            with self._lock:
                lost = self.state == "executing" and not self.brain_online()
            if lost:
                self._halt("brain_offline", latched=False)

    # ---------- inputs ----------

    def on_message(self, topic, payload):
        if self.dead():
            return
        if topic == self.topic("estop"):
            self._event("ESTOP")
            self._halt("estop", latched=True)
        elif topic == self.topic("brain_heartbeat"):
            try:
                m = json.loads(payload)
            except ValueError:
                return
            if isinstance(m, dict) and self.key and verify(m, self.key) \
                    and isinstance(m.get("ts"), (int, float)) and abs(m["ts"] - self.clock()) <= 10:
                with self._lock:
                    self._last_brain = self.clock()
        elif topic == self.topic("skill"):
            self._on_skill(payload)

    def _ack(self, sid, state, reason=None, **extra):
        if self.dead():
            return
        m = {"v": 1, "id": sid, "state": state, **extra}
        if reason:
            m["reason"] = reason
        for _ in range(2 if self.mode == "dup_ack" else 1):
            self.publish(self.topic("ack"), json.dumps(m), False)
        self._event(f"ack {state} {sid[:8]}" + (f" ({reason})" if reason else ""))

    def _event(self, text):
        self.log.append((self.clock(), text))

    def _check_args(self, spec, args):
        if not isinstance(args, dict) or set(args) - set(spec["args"]) \
                or any(n not in args and "default" not in a for n, a in spec["args"].items()):
            return "args do not match the manifest"
        for name, a in spec["args"].items():
            if name not in args:
                continue
            v = args[name]
            if a["type"] == "enum" and v not in a["values"]:
                return f"{name} must be one of {a['values']}"
            if a["type"] in ("int", "number"):
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not a["min"] <= v <= a["max"]:
                    return f"{name} must be {a['min']}-{a['max']}"
        return None

    def _on_skill(self, payload):
        try:
            m = json.loads(payload)
        except ValueError:
            return
        if not isinstance(m, dict) or not isinstance(m.get("id"), str):
            return
        sid = m["id"]
        if self.mode == "bad_sig" or self.key is None or not verify(m, self.key):
            return self._ack(sid, "rejected", "bad_sig")
        if not isinstance(m.get("ts"), (int, float)) or abs(m["ts"] - self.clock()) > 10:
            return self._ack(sid, "rejected", "expired")
        with self._lock:
            before = self.seen.get(sid)
            if before is None:
                self.seen[sid] = "rejected"
        if before == "accepted":
            return                                  # a QoS 1 duplicate: ignored silently
        if before == "rejected":
            return self._ack(sid, "rejected", "replay")
        skill, args = m.get("skill"), m.get("args")
        self._event(f"skill {skill} {json.dumps(args)} {sid[:8]}")
        if skill == "stop":
            self._accept(sid)
            self._halt("stop", latched=False)
            return self._ack(sid, "done", result={"state": self.state})
        if skill == "resume":
            if self.state not in ("stopped", "fault"):
                return self._ack(sid, "rejected", "wrong_state")
            self._accept(sid)
            with self._lock:
                self.state, self.latched, self.reason = "idle", False, ""
            return self._ack(sid, "done", result={"state": "idle", "pose": "stand"})
        if skill not in self.skills:
            return self._ack(sid, "rejected", "unknown_skill")
        spec = self.skills[skill]
        bad = self._check_args(spec, args)
        if bad:
            return self._ack(sid, "rejected", "bad_args")
        if not spec.get("motion", True):            # get_state / read_imu: instant
            self._accept(sid)
            res = {"state": self.state, "latched": self.latched} if skill == "get_state" else \
                {"yaw": round(self.yaw, 1), "pitch": 1.5, "roll": -0.8}
            return self._ack(sid, "done", result=res)
        if self.mode == "reject":
            return self._ack(sid, "rejected", "wrong_pose")
        if not self.brain_online():
            return self._ack(sid, "rejected", "brain_offline")
        with self._lock:
            if self.state == "fault" or (self.state == "stopped" and self.latched):
                busy = "estopped" if self.latched else "fault"
            elif self.state == "executing":
                busy = "busy"
            else:                                   # idle, or an unlatched stop (cleared by motion)
                busy = None
                self.state, self.latched, self.reason, self.current = "executing", False, "", (sid, skill)
                self._stop.clear()
        if busy:
            return self._ack(sid, "rejected", busy)
        self._accept(sid)
        threading.Thread(target=self._run, args=(sid, skill, args), daemon=True).start()

    def _accept(self, sid):
        with self._lock:
            self.seen[sid] = "accepted"
        self._ack(sid, "accepted", pi_ms=0.5)

    def _run(self, sid, skill, args):
        t = run_time(skill, args) * self.speed
        bound = min(self.skills[skill]["max_duration_s"], math.ceil(t + 2))
        self._ack(sid, "started", max_duration_s=bound)
        if self.mode == "slow":
            t = bound + 10
        if self.mode == "silent":
            t = math.inf
        if self.mode == "error_mid":
            if self._stop.wait(t / 2):
                return
            with self._lock:
                self.state, self.current = "idle", None
            return self._ack(sid, "error", "fault")
        if self._stop.wait(t if t != math.inf else None):
            return                                  # _halt already acked "stopped"
        with self._lock:
            if self.current is None or self.current[0] != sid:
                return
            self.state, self.current = "idle", None
        if skill == "walk":
            self.yaw += 0.5 * args["steps"]
        self._ack(sid, "done", result={"duration_s": round(t, 2)})

    def _halt(self, why, latched):
        with self._lock:
            cur = self.current
            self.current = None
            self.state, self.reason = "stopped", why
            self.latched = self.latched or latched
            self._stop.set()
        if cur:
            self._ack(cur[0], "stopped", why)


def main():
    ap = argparse.ArgumentParser(description="Fake Pi robot for the UNO Q (CONTRACT.md v0.2), on the TEST base")
    ap.add_argument("--mode", choices=MODES, default="ok")
    ap.add_argument("--speed", type=float, default=1.0, help="skill time multiplier (0.2 = 5x faster)")
    ap.add_argument("--start-idle", action="store_true", help="start idle instead of stopped (unlatched)")
    ap.add_argument("--dead-after", type=float, default=5.0)
    ap.add_argument("--manifest", help="JSON file to publish instead of the built-in manifest")
    ap.add_argument("--base", default=f"{cfg.NAME}-test", help="topic base name (default Julian-test)")
    args = ap.parse_args()
    if args.base == cfg.NAME:
        sys.exit(f"refusing to run on the real base ME193/q/{cfg.NAME}: that belongs to the real Pi (CONTRACT v0.2)")
    base = f"ME193/q/{args.base}/robot"

    import paho.mqtt.client as mqtt
    key = load_key()
    if key is None:
        sys.exit("no shared secret: set ROBOT_KEY or create board/llmagent/python/secrets/robot_key")
    manifest = json.loads(Path(args.manifest).read_text()) if args.manifest else None

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"mockrobot-{int(time.time())}",
                         protocol=mqtt.MQTTv5, transport="websockets")
    client.ws_set_options(path=cfg.BROKER_WS_PATH)
    client.will_set(f"{base}/heartbeat", json.dumps({"v": 1, "state": "offline"}), qos=1, retain=True)

    def publish(topic, text, retain):
        client.publish(topic, text, qos=1 if retain or topic.endswith("/ack") else 0, retain=retain)

    robot = MockRobot(publish, key, manifest, args.mode, args.speed, args.start_idle, args.dead_after, base=base)

    def on_connect(c, u, f, rc, p):
        for t in ("skill", "estop", "brain_heartbeat"):
            c.subscribe(f"{base}/{t}", qos=1)
        print(f"[mock] connected on {base}; mode {args.mode}, state {robot.state}, manifest "
              f"{robot.manifest['version']} ({', '.join(robot.skills)})", flush=True)

    client.on_connect = on_connect
    client.on_message = lambda c, u, m: robot.on_message(m.topic, m.payload)
    client.connect(cfg.BROKER_HOST, cfg.BROKER_PORT, keepalive=10)
    client.loop_start()
    time.sleep(1.0)
    robot.start()
    printed, brain_seen = 0, None
    try:
        while True:
            time.sleep(0.2)
            for t, e in robot.log[printed:]:
                print(f"[mock {time.strftime('%H:%M:%S', time.localtime(t))}] {e}", flush=True)
            printed = len(robot.log)
            b = robot.brain_online()
            if b != brain_seen:
                brain_seen = b
                print(f"[mock] UNO Q brain heartbeat {'present (signed OK)' if b else 'ABSENT'}; "
                      f"state {robot.state}{' latched' if robot.latched else ''}", flush=True)
    except KeyboardInterrupt:
        publish(f"{base}/heartbeat", json.dumps({"v": 1, "state": "offline"}), True)
        robot.close()
        time.sleep(0.5)
        client.loop_stop()


if __name__ == "__main__":
    main()
