"""The agent: gate -> queue -> planner -> validator -> sequencer, plus e-stop and /status.

Stage 4: plans can contain robot skills (from the Pi's manifest, see catalog.py). The sequencer
runs steps in order; a robot step is signed, sent on robot/skill and waited for (accepted ->
started -> done, robot.py). Any failure stops the plan, shows ERR and is reported on the reply
topic. Nothing is ever retried.

Threads (PLAN.md section 1):
  - MQTT thread (paho): calls on_message(). Only the gate runs here, plus the two fast paths
    (e-stop and /status), so they are never stuck behind a running command.
  - worker thread: takes one job at a time from the queue and plans, validates, executes it.
  - main loop: heartbeat() every 5 s (retained status), brain_heartbeat() every 1 s (to the Pi).

The MCU and MQTT are passed in as functions (bridge_call, publish), so this file runs
unchanged on a laptop with fakes (tests/) and on the board with the real Bridge and paho.
"""

import collections
import itertools
import json
import queue
import threading
import time

from . import config as cfg
from . import planner_keyword
from . import manifest as manifest_mod
from .catalog import Catalogs
from .gate import Gate
from .robot import RobotError, RobotLink, StepCancelled
from .signing import sign
from .state import State
from .validator import PlanError, validate


class Cancelled(Exception):
    pass


class Context:
    """What a skill may touch. Skills get validated args and this; nothing else."""

    def __init__(self, agent):
        self.agent = agent

    def bridge(self, name, *args):
        return self.agent.bridge(name, *args)

    def publish(self, topic, msg):
        self.agent.publish(topic, msg)

    def publish_status(self, topic):
        self.agent.publish_status(topic, retain=False)

    def sleep(self, seconds):
        if self.agent.cancel.wait(seconds):
            raise Cancelled()

    def estop(self, why, robot=True):
        self.agent.estop(why)
        raise Cancelled()


class Agent:
    def __init__(self, bridge_call, publish, planner=planner_keyword.plan, planner_name="keyword", robot_key=None):
        self._bridge_call = bridge_call
        self._publish = publish
        self.catalogs = Catalogs()
        self.catalogs.on_change(self._catalog_changed)
        self.robot = RobotLink(lambda topic, text: self.publish(topic, text, budget=False), key=robot_key)
        self._bridge_lock = threading.Lock()
        self.planner = planner
        self.state = State(on_change=lambda: self.publish_status(cfg.STATUS_TOPIC, retain=True))
        self.state.update(notify=False, planner=planner_name)
        self.gate = Gate()
        self.jobs = queue.Queue()
        self.cancel = threading.Event()
        self._ids = itertools.count(1)
        self._reply_times = collections.deque()
        self._reply_lock = threading.Lock()
        self.ctx = Context(self)
        self._worker = threading.Thread(target=self._work, name="worker", daemon=True)

    def start(self):
        self._worker.start()
        if hasattr(self.planner, "warmup"):
            threading.Thread(target=self.planner.warmup, name="llm-warmup", daemon=True).start()
        try:
            self.bridge("matrix_clear")         # safe state on start: nothing shown, motors off
            self.bridge("estop")
        except Exception as e:                  # reported on /status; the agent still runs
            self.state.update(last_error=f"MCU not answering at start: {e}")
        self.state.update(state="idle")

    # ---------- outputs ----------

    def bridge(self, name, *args):
        with self._bridge_lock:
            try:
                r = self._bridge_call(name, *args)
            except Exception:
                self.state.update(mcu=False)
                raise
        self.state.update(notify=False, mcu=True)
        self._note_matrix(name, args)
        return r

    MATRIX_OPS = {"matrix_text": ("text", "speed_ms"), "matrix_flash": ("text", "times", "interval_ms"),
                  "countdown": ("seconds", "end_text"), "matrix_clear": (), "estop": ()}

    def _note_matrix(self, name, args):
        """Put what the LED matrix now shows in the status, so the laptop GUI can mirror it."""
        if name not in self.MATRIX_OPS:
            return
        self._matrix_n = getattr(self, "_matrix_n", 0) + 1     # same text twice is still news
        m = {"op": "matrix_clear" if name == "estop" else name, "n": self._matrix_n}
        m.update(zip(self.MATRIX_OPS[name], args))
        self.state.update(matrix=m)

    def publish(self, topic, msg, retain=False, budget=True):
        if budget:
            with self._reply_lock:
                now = time.monotonic()
                while self._reply_times and now - self._reply_times[0] > 60:
                    self._reply_times.popleft()
                if len(self._reply_times) >= cfg.REPLIES_PER_MIN:
                    raise PlanError(f"more than {cfg.REPLIES_PER_MIN} replies per minute")
                self._reply_times.append(now)
        payload = msg.encode("utf-8")
        self.gate.note_published(topic, payload)
        self._publish(topic, payload, retain)

    def publish_status(self, topic, retain=False):
        snap = self.state.snapshot()
        snap["queue"] = self.jobs.qsize()
        cat = self.catalogs.current()
        snap["robot"] = {**self.robot.summary(), "manifest": cat.manifest_version,
                         "skills": sorted(cat.robot)}
        try:
            self.publish(topic, json.dumps(snap, separators=(",", ":")), retain=retain, budget=False)
        except Exception:
            pass                                # status must never take the agent down

    def heartbeat(self):
        self.publish_status(cfg.STATUS_TOPIC, retain=True)

    def brain_heartbeat(self):
        """Every 1 s, from the main loop (never the worker): the Pi stops if these stop for 3 s.
        Signed (CONTRACT v0.2), so nobody else on the public broker can keep the robot going."""
        if self.robot.key is None:
            return                                  # the Pi would drop it anyway
        try:
            msg = {"v": 1, "ts": int(time.time())}
            msg["sig"] = sign(msg, self.robot.key)
            self.publish(cfg.ROBOT_BRAIN_HEARTBEAT_TOPIC, json.dumps(msg, separators=(",", ":")), budget=False)
        except Exception:
            pass

    def show(self, text):
        """A state word on the matrix (THINK, the skill, DONE, ERR, STOP). Never fails the plan."""
        try:
            self.bridge("matrix_text", text, cfg.SCROLL_MS_DEFAULT)
        except Exception:
            pass

    # ---------- inputs ----------

    def on_message(self, topic, payload):
        """Called from the MQTT thread for every message on the command topic."""
        decision, detail = self.gate.check(topic, payload, self.jobs.qsize())
        if decision == "estop":
            self.estop("mqtt")
        elif decision == "status":
            self.publish_status(cfg.STATUS_TOPIC, retain=True)
        elif decision == "resume":
            self.resume()
        elif decision == "command":
            job = {"id": f"j{next(self._ids)}", "cmd": detail, "received": time.time()}
            self.state.count("received")
            self.jobs.put(job)
            self.state.update(queue=self.jobs.qsize(), last_cmd=detail[:120])
        elif decision == "reject":
            self.state.count("rejected")
            self.state.update(last_error=f"rejected: {detail}")
        return decision, detail

    def on_robot_message(self, topic, payload, retained=False):
        """Called from the MQTT thread for the robot/* topics. Never blocks."""
        if topic == cfg.ROBOT_ACK_TOPIC:
            if not retained:
                self.robot.on_ack(payload)
        elif topic == cfg.ROBOT_HEARTBEAT_TOPIC:
            self.robot.on_heartbeat(payload, retained)
        elif topic == cfg.ROBOT_TELEMETRY_TOPIC:
            self.robot.on_telemetry(payload)
        elif topic == cfg.ROBOT_MANIFEST_TOPIC:
            self.on_manifest(payload)

    def on_manifest(self, payload):
        if not payload:                                     # retained manifest cleared
            self.catalogs.clear_robot()
            self.state.update(manifest={"version": None, "status": "cleared"})
            return
        try:
            version, skills, warnings, hidden = manifest_mod.parse(payload)
        except manifest_mod.ManifestError as e:
            self.catalogs.clear_robot()                     # never keep planning with a manifest we can't read
            self.state.update(manifest={"version": None, "status": f"rejected: {e}"[:120]})
            return
        import hashlib
        self.catalogs.set_manifest(version, skills, warnings, digest=hashlib.sha1(payload).hexdigest())
        self.state.update(manifest={"version": version, "status": "ok", "skills": [s.name for s in skills],
                                    "query_skills": hidden,
                                    **({"warnings": [w[:80] for w in warnings[:4]]} if warnings else {})})

    def _catalog_changed(self, catalog):
        print(f"[robot] catalog {catalog.version}: robot skills {sorted(catalog.robot)}"
              + (f", warnings {catalog.warnings}" if catalog.warnings else ""), flush=True)
        if hasattr(self.planner, "rewarm"):
            self.planner.rewarm(catalog)

    def resume(self):
        """The exact word "resume" (gate fast path): a signed resume to the Pi. Never from the LLM."""
        try:
            sid = self.robot.send_unsupervised("resume")
            self.state.update(last_error=None, last_result={"job": "resume", "ok": True, "detail": f"resume sent ({sid[:8]})", "ms": 0})
        except Exception as e:
            self.state.update(last_error=f"resume failed: {e}")

    def on_mqtt(self, connected):
        self.state.update(mqtt=connected)
        if not connected:
            # No robot/estop here: it can't reach the Pi now, and paho would deliver it after the
            # reconnect, latching the robot seconds later (Stage 4 bench). The Pi stops on its own
            # 3 s after our signed brain heartbeats stop arriving (CONTRACT v0.2, unlatched).
            self.estop("mqtt disconnected", robot=False)

    def estop(self, why, robot=True):
        """Immediate: robot estop first, then cancel the running plan, drop queued jobs, tell the MCU.
        No planner involved."""
        if robot:
            try:
                self.robot.estop()                  # first: the one thing that stops motion
            except Exception:
                pass                                    # no broker: the Pi stops on its own (no brain heartbeat)
        self.cancel.set()
        if hasattr(self.planner, "cancel"):
            self.planner.cancel()                   # abort a model request in flight
        dropped = 0
        while True:
            try:
                self.jobs.get_nowait()
                dropped += 1
            except queue.Empty:
                break
        self.state.count("estops")
        try:
            self.bridge("estop")
            err = f"stopped ({why})" + (f", dropped {dropped} queued" if dropped else "")
        except Exception as e:
            err = f"stopped ({why}) but MCU did not answer: {e}"
        self.show("STOP")
        self.state.update(state="idle", job=None, queue=0, last_error=err)

    # ---------- the worker ----------

    def _work(self):
        while True:
            job = self.jobs.get()
            self.cancel.clear()
            self.state.update(job=job, queue=self.jobs.qsize(), plan=None)
            t0 = time.monotonic()
            ok, detail, reply_topic, drew = False, "", cfg.DEFAULT_REPLY_TOPIC, False
            catalog = self.catalogs.current()       # one snapshot for planning, checking and running
            try:
                self.state.update(state="thinking")
                self.show("THINK")
                if getattr(self.planner, "uses_catalog", False):
                    raw = self.planner(job["cmd"], catalog)
                else:
                    raw = self.planner(job["cmd"])
                if raw is None:
                    raise PlanError("command not understood")
                used = getattr(self.planner, "last_used", self.state.get("planner"))
                plan, notes = validate(raw, job["cmd"], catalog)
                reply_topic = next((s["args"]["topic"] for s in plan["steps"] if s["args"].get("topic")),
                                   cfg.DEFAULT_REPLY_TOPIC)
                if any(catalog.get(s["skill"]).robot for s in plan["steps"]):
                    why = self.robot.preflight()
                    if why:
                        raise PlanError(f"robot unavailable: {why}")
                self.state.update(plan={"steps": [s["skill"] for s in plan["steps"]], "step": 0,
                                        "catalog": catalog.version})
                result, drew = self._execute(plan, catalog, time.monotonic())
                detail = f"[{used}] " + result
                if notes:
                    detail += " (" + "; ".join(notes) + ")"
                ok = True
            except (Cancelled, StepCancelled):
                detail = "cancelled by stop"
            except (PlanError, RobotError) as e:
                used = getattr(self.planner, "last_used", "")
                kind = "invalid plan" if isinstance(e, PlanError) else "robot step failed"
                detail = f"{kind}{f' [{used}]' if used and kind == 'invalid plan' else ''}: {e}"
            except Exception as e:              # a skill failed (e.g. MCU timeout), or stop aborted the model
                detail = "cancelled by stop" if self.cancel.is_set() else f"failed: {type(e).__name__}: {e}"
            ms = round((time.monotonic() - t0) * 1000)
            self.state.count("done" if ok else "failed")
            result = {"job": job["id"], "ok": ok, "detail": detail[:200], "ms": ms}
            print(f"[job] {job['id']} {'ok' if ok else 'FAILED'} in {ms} ms: {detail[:150]}", flush=True)
            if self.cancel.is_set():
                self.state.update(last_result=result)       # estop already set idle + its message
                continue
            if ok:
                if not drew:
                    self.show("DONE")
            else:
                self.show("ERR")
                try:                                        # the user hears about every failure
                    self.publish(reply_topic, f"error: {detail}"[:cfg.REPLY_MSG_MAX])
                except Exception:
                    pass
            self.state.update(state="idle", job=None, last_result=result,
                              **({} if ok else {"last_error": detail[:200]}))

    def _execute(self, plan, catalog, t0):
        """Runs the steps in order. Returns (summary, whether the plan's last matrix write was its own)."""
        done, drew = [], False
        for i, step in enumerate(plan["steps"]):
            if self.cancel.is_set():
                raise Cancelled()
            if time.monotonic() - t0 > cfg.PLAN_MAX_S + cfg.ROBOT_PLAN_MAX_S:
                raise PlanError("plan ran too long")
            skill = catalog.get(step["skill"])
            self.state.update(state=f"executing:{skill.name}", plan={**self.state.get("plan"), "step": i + 1})
            if skill.robot:
                self.show(skill.name)
                drew = False
                live = self.catalogs.current()          # the manifest may have changed since planning
                if live.version != catalog.version:
                    self._recheck(step, live)
                res = self.robot.run_step(skill, step["args"], self.cancel,
                                          on_phase=lambda ph: self.state.update(notify=False, robot_phase=ph))
                done.append(f"{skill.name} done" + (f" {json.dumps(res)[:60]}" if res else ""))
            else:
                done.append(skill.run(self.ctx, step["args"]))
                if skill.draws or step["args"].get("output") in ("matrix", "both"):
                    drew = True
        return "; ".join(done), drew

    def _recheck(self, step, live):
        """A robot step is checked again against the live manifest just before it's sent."""
        skill = live.get(step["skill"])
        if skill is None or not skill.robot:
            raise PlanError(f"robot no longer offers {step['skill']} (manifest {live.manifest_version})")
        from .validator import _check_args
        _check_args(skill, step["args"])
