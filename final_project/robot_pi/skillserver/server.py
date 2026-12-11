"""The skill server: MQTT in/out, state machine, executor and monitor threads.

Threads
  paho network thread  receives everything. E-stop and stop are handled right
                       there (they only take the gate lock + one bus write).
                       Never does slow bus reads.
  executor             runs one motion skill at a time.
  monitor              heartbeat (1 Hz), brain watchdog (10 Hz), health poll,
                       systemd watchdog.
  imu (optional)       50 Hz sampling, telemetry, tip-over trip.

States (contract v0.2): idle -> executing -> idle; any -> stopped. A stop is
latched (estop, IMU tilt) or not (stop skill, brain loss, disconnect). fault =
servo bus / internal error, latched by definition. Latches clear only with a
signed resume; an unlatched stop clears with the next valid motion skill.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import socket
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt
import yaml

from pentapod import config as pcfg
from pentapod.lx16a import LX16AError
from pentapod.gait import GaitError
from pentapod.motion import Robot
from pentapod.moves import plan_wave, sit_moves
from pentapod.trot import TrotGait, TrotState, trot_params
from skillserver import skills as sk
from skillserver.contract import (MAX_PAYLOAD_BYTES, STOPPED_REASONS, V, Reject, Topics,
                                  Verifier, load_key, peek_id)
from skillserver.fakebus import FakeBus
from skillserver.claw import open_claw
from skillserver.imu import open_imu
from skillserver.safety import HealthSnapshot, MotionGate, Stopped, power_problem, read_health

log = logging.getLogger("skillserver")
ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "skillserver.yaml"


def load_config(path: Path | str = CONFIG_PATH) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def sd_notify(msg: str) -> None:
    """Tell systemd we're alive (no-op when not run under systemd)."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.send(msg.encode())
    except OSError:
        pass


class SkillServer:
    def __init__(self, cfg: dict, *, dry_run: bool, selftest: bool = False):
        self.cfg, self.dry_run = cfg, dry_run
        if selftest and not dry_run:
            raise ValueError("self-test skills are dry-run only")
        self.hc = cfg["health"]
        self.topics = Topics(cfg["mqtt"]["topic_prefix"])
        sec = cfg["security"]
        self.verifier = Verifier(load_key(sec["key_file"]), sec["ts_window_s"],
                                 sec["replay_ttl_s"], sec["max_payload_bytes"])
        self._accepted: dict[str, float] = {}   # id -> time; duplicates of these are ignored
        self.specs = sk.registry(selftest)
        self.started_at = time.time()

        logfile = ROOT / cfg["logging"]["file"]
        logfile.parent.mkdir(parents=True, exist_ok=True)
        self._logf = open(logfile, "a", buffering=1)
        self._log_lock = threading.Lock()

        servos = pcfg.load_servos()
        bus = FakeBus(servos) if dry_run else None
        self.robot = Robot(servos=servos, bus=bus)
        self.gate = MotionGate(self.robot)
        self.claw = open_claw(self.robot.cfg.get("claw"), dry_run)
        if self.claw is None:
            self.specs.pop("claw", None)     # not fitted / PWM not set up: don't offer it

        self._lock = threading.RLock()
        self.state = "idle"
        self.latched = False             # stopped + latched: needs a signed resume
        self.reason = ""                 # why stopped / fault
        self.current: dict | None = None  # running skill {id, skill, t_start}
        self.brain_last = 0.0            # monotonic time of last valid brain heartbeat
        self.health = HealthSnapshot()
        self._queue: queue.Queue = queue.Queue(maxsize=1)
        self._quit = threading.Event()
        self.connected = False
        self.transport = "tcp"

        self.imu = None
        self._imu_n = 0
        self.shutdown_summary = ""
        self.mqttc: mqtt.Client | None = None

    # ---- logging ------------------------------------------------------------
    def jlog(self, event: str, **fields) -> None:
        rec = {"ts": round(time.time(), 3), "event": event, **fields}
        with self._log_lock:
            self._logf.write(json.dumps(rec, default=str) + "\n")
        log.info("%s %s", event, {k: v for k, v in fields.items() if k != "result"})

    # ---- publishing -----------------------------------------------------------
    def publish(self, topic: str, obj: dict, *, qos: int = 1, retain: bool = False) -> None:
        if self.mqttc is not None:
            self.mqttc.publish(topic, json.dumps(obj, default=str), qos=qos, retain=retain)

    def ack(self, cid: str | None, state: str, reason: str = "", *, skill: str | None = None,
            detail: str = "", **extra) -> None:
        """Publish a v0.2 ack. `skill` and `detail` go to the local log only."""
        msg = {"v": V, "id": cid, "state": state, "reason": reason, **extra}
        raw = json.dumps(msg, default=str)
        if len(raw) > MAX_PAYLOAD_BYTES:   # contract: every payload <= 2 KB
            self.jlog("ack_too_big", id=cid, bytes=len(raw))
            msg["result"] = {"truncated": True}
        self.publish(self.topics.ack, msg)
        self.jlog("ack", skill=skill, detail=detail, **msg)

    @property
    def brain_online(self) -> bool:
        return time.monotonic() - self.brain_last < self.cfg["heartbeat"]["brain_timeout_s"]

    def heartbeat_msg(self) -> dict:
        h = self.health
        with self._lock:
            cur = self.current
            return {"v": V, "ts": int(time.time()), "state": self.state,
                    "latched": self.state == "fault" or (self.state == "stopped" and self.latched),
                    "reason": self.reason, "skill": cur and cur["skill"], "id": cur and cur["id"],
                    "pose": h.pose, "battery_v": None,
                    # extras (contract v0.2: the UNO Q ignores unknown ones)
                    "brain_online": self.brain_online,
                    "servo_v_min": h.servo_v_min, "servo_v_max": h.servo_v_max,
                    "servo_temp_max": h.servo_temp_max,
                    "pi_undervolt": h.pi_undervolt_now, "imu": self.imu is not None,
                    "tilt": self.imu.reading()["tilt"] if self.imu else None,
                    "claw": self.claw.state if self.claw else None,
                    "dry_run": self.dry_run, "uptime_s": round(time.time() - self.started_at)}

    def send_heartbeat(self) -> None:
        self.publish(self.topics.heartbeat, self.heartbeat_msg(), qos=0, retain=True)

    def publish_manifest(self) -> None:
        self._manifest_bytes = json.dumps(self.manifest(), sort_keys=True).encode()
        if self.mqttc is not None:
            self.mqttc.publish(self.topics.skills, self._manifest_bytes, qos=1, retain=True)

    def manifest(self) -> dict:
        return sk.manifest(self.specs, {"name": "rocky", "legs": 5, "dry_run": self.dry_run,
                                        "imu": "mpu6050" if self.imu else None})

    # ---- stop paths (any thread) --------------------------------------------------
    def freeze(self, new_state: str, reason: str, latched: bool = False) -> None:
        """Freeze and hold. new_state is "stopped" or "fault". Never weakens a latch."""
        ms = self.gate.freeze(reason)
        with self._lock:
            keep = self.state == "fault" or (self.state == "stopped" and self.latched
                                              and new_state == "stopped" and not latched)
            if not keep:
                self.state, self.reason = new_state, reason
                self.latched = latched if new_state == "stopped" else True
        self.jlog("freeze", state=new_state, reason=reason, latched=latched,
                  bus_wait_ms=round(ms, 2))
        self.send_heartbeat()

    @property
    def is_latched(self) -> bool:
        return self.state == "fault" or (self.state == "stopped" and self.latched)

    def on_tilt(self, tilt: float) -> None:
        if not self.is_latched:
            self.jlog("tilt_trip", tilt_deg=round(tilt, 1))
            self.freeze("stopped", "tilt", latched=True)

    def on_imu_sample(self) -> None:
        self._imu_n += 1
        every = max(1, round(self.cfg["imu"]["rate_hz"] / self.cfg["imu"]["telemetry_hz"]))
        if self._imu_n % every == 0 and self.connected:
            self.publish(self.topics.telemetry, self.imu.reading(), qos=0)

    # ---- MQTT callbacks ----------------------------------------------------------
    def on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            self.jlog("mqtt_connect_failed", reason=str(reason_code))
            return
        self.connected = True
        client.subscribe([(self.topics.skill, 1), (self.topics.estop, 1),
                          (self.topics.brain_heartbeat, 0), (self.topics.skills, 1)])
        self.publish_manifest()
        self.send_heartbeat()
        self.jlog("mqtt_connected", transport=self.transport)

    def on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.connected = False
        self.jlog("mqtt_disconnected", reason=str(reason_code))
        if self.state == "executing":
            self.freeze("stopped", "disconnected")

    def on_message(self, client, userdata, msg):
        t_recv = time.perf_counter()
        try:
            if msg.topic == self.topics.estop:
                src = msg.payload[:200].decode(errors="replace")
                self.freeze("stopped", "estop", latched=True)
                self.jlog("estop", source=src, retained=msg.retain,
                          pi_ms=round((time.perf_counter() - t_recv) * 1000, 2))
            elif msg.topic == self.topics.skills:
                # Public broker: anyone can overwrite or clear our retained manifest.
                if msg.payload != getattr(self, "_manifest_bytes", None):
                    self.jlog("manifest_overwritten", payload=msg.payload[:200])
                    self.publish_manifest()
            elif msg.topic == self.topics.brain_heartbeat:
                self.on_brain_heartbeat(msg.payload)
            elif msg.topic == self.topics.skill:
                if msg.retain:
                    self.jlog("ignored_retained_skill")
                    return
                self.on_skill(msg.payload, t_recv)
        except Exception as e:  # noqa: BLE001  never let the network thread die
            log.exception("on_message")
            self.jlog("internal_error", where="on_message", error=repr(e))

    def on_brain_heartbeat(self, payload: bytes) -> None:
        if self.cfg["security"]["require_signed_brain_heartbeat"]:
            try:
                self.verifier.verify_heartbeat(payload)
            except Reject as r:
                self.jlog("brain_heartbeat_rejected", code=r.code, detail=r.detail)
                return
        was = self.brain_online
        self.brain_last = time.monotonic()
        if not was:
            self.jlog("brain_online")

    # ---- the command pipeline -------------------------------------------------------
    def on_skill(self, payload: bytes, t_recv: float) -> None:
        cid, name = peek_id(payload), None
        try:
            cmd = self.verifier.verify_skill(payload)
            cid, name = cmd["id"], cmd["skill"]
        except Reject as r:
            if r.code == "replay" and cid in self._accepted:
                # QoS 1 can deliver twice: a duplicate of an accepted id is ignored silently.
                self.jlog("duplicate_ignored", id=cid)
                return
            self.ack(cid, "rejected", r.code, skill=name, detail=r.detail)
            return
        self.dispatch(cid, name, cmd["args"], t_recv)

    def dispatch(self, cid: str, name: str, raw_args: dict, t_recv: float) -> bool:
        """Check and start a verified command (MQTT) or a local one (tools/console.py):
        the same preconditions, acks and executor either way. False if rejected."""
        try:
            spec = self.specs.get(name)
            if spec is None:
                raise Reject("unknown_skill", name)
            args = spec.validate(raw_args)
            self.jlog("command", id=cid, skill=name, args=args)
            if spec.motion:
                self.admit_motion(spec, cid)      # raises Reject if not allowed
            else:
                self.admit_instant(spec)
        except Reject as r:
            self.ack(cid, "rejected", r.code, skill=name, detail=r.detail)
            return False
        now = time.time()
        for k in [k for k, t in self._accepted.items() if now - t > self.verifier.ttl]:
            del self._accepted[k]
        self._accepted[cid] = now
        self.ack(cid, "accepted", skill=name,
                 pi_ms=round((time.perf_counter() - t_recv) * 1000, 2))
        if spec.motion:
            self._queue.put_nowait((spec, cid, args))
        else:
            self.run_instant(spec, cid, args)
        return True

    def admit_motion(self, spec: sk.SkillSpec, cid: str) -> None:
        with self._lock:
            if self.state == "fault":
                raise Reject("fault", f"{self.reason}; send resume")
            if self.state == "stopped" and self.latched:
                raise Reject("estopped", f"latched ({self.reason}); send resume")
            if self.state == "executing" or not self._queue.empty():
                raise Reject("busy", f"running {self.current and self.current['skill']}")
            if not self.brain_online:
                raise Reject("brain_offline", "no brain heartbeat")
            p = power_problem(self.health, self.hc, during=False) if spec.bus_power else None
            if p:
                raise p
            if sk.ANY not in spec.starts_from and self.health.pose not in spec.starts_from:
                raise Reject("wrong_pose", f"pose is {self.health.pose}, "
                             f"{spec.name} needs {spec.starts_from}")
            if self.state == "stopped":   # unlatched stop: the next motion skill clears it
                self.gate.clear()
            self.state, self.reason, self.latched = "executing", "", False
            self.current = {"id": cid, "skill": spec.name, "t_start": time.time()}

    def admit_instant(self, spec: sk.SkillSpec) -> None:
        """Preconditions of non-motion skills, checked before `accepted` (v0.2:
        a refusal is a single `rejected`)."""
        if spec.name == "resume":
            with self._lock:
                if self.state not in ("stopped", "fault"):
                    raise Reject("wrong_state", f"state is {self.state}, nothing to resume")
            tilt = self.imu.reading()["tilt"] if self.imu else 0.0
            if self.imu and tilt > self.cfg["imu"]["tilt_warn_deg"]:
                raise Reject("still_unsafe", f"tilted {tilt:.0f} deg")
        elif spec.name == "read_imu" and not self.imu:
            raise Reject("no_imu", "no IMU detected")

    def run_instant(self, spec: sk.SkillSpec, cid: str, args: dict) -> None:
        self.ack(cid, "started", skill=spec.name, max_duration_s=spec.max_duration_s)
        try:
            if spec.name == "stop":
                self.freeze("stopped", "stop")
                result = {"state": self.state}
            elif spec.name == "resume":
                with self._lock:
                    self.gate.clear()
                    self.state, self.reason, self.latched = "idle", "", False
                self.jlog("resumed")
                self.send_heartbeat()
                result = {"state": "idle", "pose": self.health.pose}
            elif spec.name == "get_state":
                result = self.heartbeat_msg()
                result["joints"] = self.health.joints
                result["health_age_s"] = round(time.time() - self.health.ts, 1)
                result["imu_reading"] = self.imu.reading() if self.imu else None
            elif spec.name == "read_imu":
                result = self.imu.reading()
            else:
                raise RuntimeError(f"no handler for instant skill {spec.name}")
        except Exception as e:  # noqa: BLE001
            log.exception("instant skill %s", spec.name)
            self.ack(cid, "error", "fault", skill=spec.name, detail=repr(e))
            return
        self.ack(cid, "done", skill=spec.name, result=result)

    # ---- executor ------------------------------------------------------------------
    def executor(self) -> None:
        while not self._quit.is_set():
            try:
                spec, cid, args = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            t0 = time.perf_counter()
            state, reason, detail, result = "done", "", "", None
            try:
                self.ack(cid, "started", skill=spec.name, max_duration_s=spec.max_duration_s)
                self.refresh_health()
                p = power_problem(self.health, self.hc, during=False) if spec.bus_power else None
                if p:
                    raise p
                result = getattr(self, "skill_" + spec.name)(args) or {}
                result["duration_s"] = round(time.perf_counter() - t0, 3)
            except Stopped as s:
                state = "stopped" if s.reason in STOPPED_REASONS else "error"
                reason, detail = s.reason, "stopped during skill"
            except Reject as r:
                self.freeze("stopped", r.code)
                state, reason, detail = "error", r.code, r.detail
            except (LX16AError, Exception) as e:  # noqa: BLE001
                log.exception("skill %s", spec.name)
                self.freeze("fault", f"{type(e).__name__}: {e}")
                state, reason, detail = "error", "fault", repr(e)
            finally:
                with self._lock:
                    if self.state == "executing":
                        self.state = "idle"
                    self.current = None
            extra = {"result": result} if state == "done" else {}
            self.ack(cid, state, reason, skill=spec.name, detail=detail, **extra)
            self.refresh_health()

    def check_during(self) -> None:
        """Call between motion steps of long skills: stop flag + power/temperature."""
        self.gate.check()
        self.refresh_health()
        p = power_problem(self.health, self.hc, during=True)
        if p:
            raise p

    # ---- motion skills ------------------------------------------------------------
    REACH_TOL_DEG = 10.0   # a joint further than this from its target after a move = fault

    def _reached(self, targets: dict, what: str) -> None:
        """After a move, every enabled joint must be near its target (catches a
        blocked or failed servo). Raising here freezes the robot into `fault`."""
        angles = self.robot.read_angles()
        off = []
        for k, v in targets.items():
            a = angles.get(k)
            if self.robot.joints[k].enabled and (a is None or abs(a - v) > self.REACH_TOL_DEG):
                off.append(f"leg {k[0]} {k[1]} at {'?' if a is None else f'{a:.0f}'} "
                           f"(target {v:.0f})")
        if off:
            raise RuntimeError(f"{what}: joints did not reach target: " + "; ".join(off))

    def skill_sit(self, args: dict) -> dict:
        if self.health.pose == "sit":
            return {"pose": "sit", "moved": False}
        moves = sit_moves(self.robot, self.robot.read_angles())   # pentapod/moves.py
        for targets, _label in moves:
            self.gate.move_wait(targets)
            self.check_during()
        self._reached(moves[-1][0], "sit")
        return {"pose": self.health.pose, "moved": True}

    def skill_stand(self, args: dict) -> dict:
        if self.health.pose == "stand":
            return {"pose": "stand", "moved": False}
        via_sit = self.health.pose != "sit"
        if via_sit:
            self.skill_sit({})
        stand = self.robot.named_pose("stand")
        self.gate.move_wait(stand)       # all thighs down together: the body rises
        self.check_during()
        self._reached(stand, "stand")
        return {"pose": self.health.pose, "moved": True, "via_sit": via_sit}

    def skill_walk(self, args: dict) -> dict:
        """Balance-leg trot (pentapod/trot.py) toward args["toward_leg"].

        The whole walk (every step plus bringing the feet home) is checked for
        balance margin and joint limits before anything moves. Stop / e-stop /
        brain loss freeze it mid-step (legs may be in the air); `stand` then
        recovers via sit.
        """
        toward, steps = args["toward_leg"], args["steps"]
        tcfg = self.robot.cfg.get("trot", {})
        smooth = tcfg.get("skill_mode", "steps") == "smooth"
        speed = float(tcfg.get("max_speed_dps") or self.robot.max_speed_dps)
        params = trot_params(self.robot.cfg)
        if smooth:
            params.phase_ms = 300
        try:
            gait = TrotGait(self.robot, params, toward)
            # ---- check the whole plan first ----
            if smooth:
                walk = gait.smooth_steps(steps, speed)
                saved = gait.state
                gait.state = TrotState(dict(walk[-1]["p1"]), frozenset(), "")
                home = gait.smooth_home(speed)
                gait.state = saved
                worst, bad = gait.check_segments(walk + home)
                limits = sorted({m for seg in walk + home for _, t in seg["ticks"]
                                 for m in self._limit_msgs(t)})
            else:
                walk = gait.plan_steps(steps)
                saved = gait.state, gait.next_pair
                for st in walk:
                    gait.advance(st)
                home = gait.plan_home()
                gait.state, gait.next_pair = saved
                worst, bad = gait.check(walk + home)
                bad = bad.label if bad else None
                limits = gait.check_limits(walk + home)
            if bad:
                raise Reject("unsafe", f"'{bad}' would leave too little balance margin")
            if limits:
                raise Reject("unsafe", "joint limits: " + "; ".join(limits[:3]))

            # ---- walk ----
            def move_wait(t, ms):
                self.gate.move_wait(t, ms)

            def send(t, ms):
                self.gate.stream(t, ms, speed)

            t0 = time.monotonic()
            for i in range(steps):
                if smooth:
                    seg = gait.smooth_steps(1, speed, last_eases=i == steps - 1)[0]
                    gait.run_segment(seg, send, self.gate.check)
                else:
                    gait.execute(gait.plan_steps(1), move_wait)
                self.check_during()          # stop flag + voltage / temperature, every step
            if smooth:
                for seg in gait.smooth_home(speed):
                    gait.run_segment(seg, send, self.gate.check)
            else:
                gait.execute(gait.plan_home(), move_wait)
            self.check_during()
        except GaitError as e:
            raise Reject("unsafe", str(e)) from None
        self._reached(self.robot.named_pose("stand"), "walk")
        return {"toward_leg": toward, "steps": steps, "mode": "smooth" if smooth else "steps",
                "planned_mm": round(steps * params.stride_mm),
                "walk_s": round(time.monotonic() - t0, 2), "min_margin_mm": round(worst),
                "pose": self.health.pose}

    def skill_claw(self, args: dict) -> dict:
        """Open or close the claw. A stop / e-stop halts it where it is (it holds)."""
        opening = args["action"] == "open"
        before = self.claw.state
        moved = self.claw.move_to(self.claw.open_deg if opening else self.claw.closed_deg,
                                  self.gate.check)
        return {"claw": self.claw.state, "was": before, "moved": moved,
                "pulse_us": round(self.claw.us)}

    def skill_wave(self, args: dict) -> dict:
        """Lift one leg as high as its calibration allows, shake it side to side,
        then put it back (pentapod/moves.py). From stand (the other 4 legs hold
        the body) or sit (the body rests on its belly). Ends where it started."""
        leg, shakes = args["leg"], args["shakes"]
        pose = self.health.pose
        try:
            plan = plan_wave(self.robot, self.robot.named_pose(pose), leg, shakes,
                             standing=pose == "stand",
                             min_margin_mm=self.robot.cfg.get("gait", {}).get("min_margin_mm", 30))
        except ValueError as e:
            raise Reject("unsafe", str(e)) from None
        for targets, _label in plan.moves:
            self.gate.move_wait(targets)
            self.check_during()
        self._reached(plan.moves[-1][0], "wave")
        out = {"leg": leg, "shakes": shakes, "lift_deg": round(plan.lift_deg, 1),
               "amplitude_deg": round(plan.amplitude_deg, 1), "from_pose": pose,
               "pose": self.health.pose}
        if plan.margin_mm is not None:
            out["margin_mm"] = round(plan.margin_mm)
        return out

    def _limit_msgs(self, targets: dict) -> list[str]:
        out = []
        for k, deg in targets.items():
            j = self.robot.joints[k]
            if j.enabled and j.to_pos(deg)[1]:
                out.append(f"leg {k[0]} {k[1]} {deg:.1f} deg")
        return out

    # ---- self-test skills ----------------------------------------------------------
    def skill_selftest_sweep(self, args: dict) -> dict:
        base = self.robot.named_pose("zero")
        for c in range(args["cycles"]):
            for d in (+5, -5, 0):
                t = {k: (v + d if k[1] == "swing" else v) for k, v in base.items()}
                self.gate.move_wait(t, ms=400)
            self.check_during()
        return {"cycles": args["cycles"]}

    # ---- monitor ------------------------------------------------------------------
    def refresh_health(self) -> None:
        try:
            self.health = read_health(self.robot)
        except Exception as e:  # noqa: BLE001
            self.jlog("health_error", error=repr(e))

    def monitor(self) -> None:
        hb_period = self.cfg["heartbeat"]["period_s"]
        hp = self.hc["period_s"]
        next_hb = next_health = 0.0
        brain_was = False
        while not self._quit.is_set():
            now = time.monotonic()
            if self.state == "executing" and not self.brain_online:
                self.freeze("stopped", "brain_offline")
            if brain_was and not self.brain_online:
                self.jlog("brain_offline")
            brain_was = self.brain_online
            if now >= next_health and self.state != "executing":
                self.refresh_health()
                next_health = now + hp
            if now >= next_hb:
                if self.connected:
                    self.send_heartbeat()
                next_hb = now + hb_period
            if self._threads_ok():
                sd_notify("WATCHDOG=1")
            self._quit.wait(0.1)

    def _threads_ok(self) -> bool:
        return all(t.is_alive() for t in self._threads)

    # ---- lifecycle --------------------------------------------------------------------
    def pick_transport(self) -> tuple[str, int]:
        m = self.cfg["mqtt"]
        try:
            with socket.create_connection((m["host"], m["port"]), timeout=3):
                return "tcp", m["port"]
        except OSError as e:
            self.jlog("tcp_unreachable", port=m["port"], error=str(e))
            return "websockets", m["ws_port"]

    def run(self) -> None:
        self.refresh_health()
        h = self.health
        self.jlog("startup", dry_run=self.dry_run, pose=h.pose, servo_v_min=h.servo_v_min,
                  claw=self.claw.state if self.claw else "not available",
                  not_answering=h.not_answering, skills=sorted(self.specs))
        if h.not_answering:
            self.state, self.reason = "fault", f"servos not answering: {h.not_answering}"
        p = power_problem(h, self.hc, during=False)
        if p:
            self.jlog("startup_power_warning", code=p.code, detail=p.detail)
        self.imu = open_imu(self.cfg["imu"], self.on_tilt, self.on_imu_sample)

        m = self.cfg["mqtt"]
        self.transport, port = self.pick_transport()
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                        client_id=f"{m['client_id_prefix']}-{secrets.token_hex(3)}",
                        transport=self.transport)
        c.will_set(self.topics.heartbeat, json.dumps({"v": V, "state": "offline"}), qos=1,
                   retain=True)
        c.reconnect_delay_set(1, 10)
        c.on_connect, c.on_disconnect, c.on_message = (self.on_connect, self.on_disconnect,
                                                        self.on_message)
        self.mqttc = c
        c.connect_async(m["host"], port, m["keepalive_s"])
        c.loop_start()

        self._threads = [threading.Thread(target=self.executor, name="executor", daemon=True)]
        mon = threading.Thread(target=self.monitor, name="monitor", daemon=True)
        for t in self._threads:
            t.start()
        mon.start()
        sd_notify("READY=1")
        try:
            while not self._quit.is_set():
                self._quit.wait(1)
        finally:
            self.shutdown()

    def shutdown_moves(self) -> str:
        """Shutdown protocol (skillserver.yaml `shutdown:`): release the claw, then
        move every leg to the `legs_to` pose (default "stand", so the robot stays
        upright; "zero" let it fall over). Nothing moves if e-stopped / tilted / faulted or the servo supply
        is low: then it just holds, as before. Returns a one-line summary."""
        sc = self.cfg.get("shutdown") or {}
        with self._lock:
            if self.is_latched:
                self.jlog("shutdown_no_motion", reason=self.reason)
                return f"no shutdown moves ({self.state}: {self.reason}); holding"
        done = []
        self.gate.clear()
        try:
            if sc.get("open_claw", True) and self.claw and self.claw.state != "open":
                self.claw.move_to(self.claw.open_deg, self.gate.check)
                done.append("claw opened")
            target = sc.get("legs_to", "stand")
            if target and target != "hold":
                self.refresh_health()
                p = power_problem(self.health, self.hc, during=False)
                if p:
                    done.append(f"legs held ({p.code}: {p.detail})")
                else:
                    if sc.get("via_sit", False) and \
                            self.health.pose not in ("stand", "sit", target):
                        self.skill_sit({})          # optional: unload the feet first
                    self.gate.move_wait(self.robot.named_pose(target))   # straight there
                    done.append(f"legs to {target} pose")
        except (Stopped, KeyboardInterrupt):
            done.append("shutdown moves stopped early; holding")
        except Exception as e:  # noqa: BLE001
            log.exception("shutdown moves")
            done.append(f"shutdown moves failed ({e}); holding")
        finally:
            try:
                self.gate.freeze("shutdown")
            except Exception:  # noqa: BLE001
                pass
        return "; ".join(done) or "nothing to do"

    def request_quit(self, *_):
        if self._quit.is_set():
            # Second Ctrl+C / SIGTERM while shutting down: abort the shutdown moves.
            self.gate.request_stop("shutdown_abort")
        self._quit.set()

    def shutdown(self) -> None:
        self._quit.set()
        sd_notify("STOPPING=1")
        try:
            self.gate.freeze("shutdown")   # stop whatever is running; hold
        except Exception:  # noqa: BLE001
            pass
        t0 = time.monotonic()               # let a running skill finish its stopped ack
        while self.current is not None and time.monotonic() - t0 < 3:
            time.sleep(0.05)
        self.shutdown_summary = self.shutdown_moves()
        self.jlog("shutdown", moves=self.shutdown_summary)
        if self.mqttc:
            self.publish(self.topics.heartbeat, {"v": V, "state": "offline"}, retain=True)
            time.sleep(0.3)
            self.mqttc.disconnect()
            self.mqttc.loop_stop()
        if self.imu:
            self.imu.stop()
        self.robot.close()
