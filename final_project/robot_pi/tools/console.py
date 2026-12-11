"""Run Rocky's skills from the terminal: the skill server, with you as the brain.

    python -m tools.console              # real servos + claw
    python -m tools.console --dry-run    # nothing moves (servo bus and claw simulated)

No MQTT: commands go straight into the skill server's own checks, executor and
safety (balance / limit checks, voltage, temperature, stop). Don't run it at
the same time as the skill server: they would fight over the servo bus.

Commands (arguments in the order listed by `help`, or as name=value):
    stand / sit
    walk 1 4             walk 4 steps toward leg 1  (= walk toward_leg=1 steps=4)
    wave 3 2             wave leg 3, 2 shakes
    claw close / claw open
    get_state            full state as JSON
    status               one-line summary
    stop  (or Ctrl+C)    freeze and hold where it is; the next motion command clears it
    estop                freeze and LATCH: needs `resume` before anything moves again
    resume               clear an estop / fault (never moves)
    help                 list the skills and their arguments
    q                    quit: shutdown protocol = open the claw, legs to the stand pose
                         (skipped if e-stopped/faulted/low voltage; Ctrl+C stops it)

Chain commands with `;` to run them one after another, e.g.
    claw close; walk 1 4; claw open
Each waits for the previous one to finish; a stop or error ends the chain.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
import uuid
from pathlib import Path

from skillserver.server import SkillServer, load_config

TERMINAL = ("done", "error", "rejected", "stopped")


def other_server_running() -> int | None:
    me = os.getpid()
    for p in Path("/proc").iterdir():
        if not p.name.isdigit() or int(p.name) == me:
            continue
        try:
            cmd = (p / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if b"skillserver" in cmd and b"-m" in cmd:
            return int(p.name)
    return None


class Console:
    def __init__(self, srv: SkillServer):
        self.srv = srv
        self.done: dict[str, threading.Event] = {}
        self.final: dict[str, dict] = {}
        self._orig_ack = srv.ack
        srv.ack = self.ack                 # print every ack as it happens

    # ---- acks ---------------------------------------------------------------------
    def ack(self, cid, state, reason="", *, skill=None, detail="", **extra):
        self._orig_ack(cid, state, reason, skill=skill, detail=detail, **extra)
        if state == "accepted":
            return
        line = f"  [{skill}] {state}"
        if reason:
            line += f": {reason}"
        if detail:
            line += f" ({detail})"
        if state == "started" and extra.get("max_duration_s"):
            line += f"  (max {extra['max_duration_s']} s)"
        if state == "done" and extra.get("result") is not None and skill != "get_state":
            line += "  " + json.dumps(extra["result"])
        print(line, flush=True)
        if skill == "get_state" and state == "done":
            print(json.dumps(extra.get("result"), indent=2, default=str))
        if state in TERMINAL and cid in self.done:
            self.final[cid] = {"state": state, "reason": reason}
            self.done[cid].set()

    # ---- commands -------------------------------------------------------------------
    def parse(self, text: str) -> tuple[str, dict]:
        words = text.split()
        name, rest = words[0], words[1:]
        spec = self.srv.specs.get(name)
        args, pos = {}, list(spec.args) if spec else []
        for i, w in enumerate(rest):
            if "=" in w:
                k, v = w.split("=", 1)
            elif i < len(pos):
                k, v = pos[i], w
            else:
                raise ValueError(f"too many arguments for {name}")
            args[k] = self._value(v)
        return name, args

    @staticmethod
    def _value(v: str):
        for cast in (int, float):
            try:
                return cast(v)
            except ValueError:
                pass
        return {"true": True, "false": False}.get(v.lower(), v)

    def run(self, name: str, args: dict) -> dict:
        """Submit one command and wait until it finishes. Ctrl+C = stop."""
        cid = uuid.uuid4().hex[:12]
        self.done[cid] = threading.Event()
        if not self.srv.dispatch(cid, name, args, time.perf_counter()):
            return self.final.get(cid, {"state": "rejected"})
        try:
            while not self.done[cid].wait(0.1):
                pass
        except KeyboardInterrupt:
            print("\n  Ctrl+C: STOP")
            self.stop()
            self.done[cid].wait(5)
        return self.final.get(cid, {"state": "?"})

    def stop(self):
        self.srv.dispatch(uuid.uuid4().hex[:12], "stop", {}, time.perf_counter())

    def status(self):
        h = self.srv.heartbeat_msg()
        latch = " LATCHED" if h["latched"] else ""
        print(f"  state {h['state']}{latch}{(' (' + h['reason'] + ')') if h['reason'] else ''}"
              f" | pose {h['pose']} | claw {h['claw']} | servos {h['servo_v_min']} V, "
              f"hottest {h['servo_temp_max']} C" + (" | DRY RUN" if h["dry_run"] else ""))

    def help(self):
        print(__doc__.split("Commands")[1].split("Chain")[0].split("\n", 1)[1].rstrip())
        print("\n  Skills and their arguments (in order):")
        for name, spec in self.srv.specs.items():
            if spec.hidden:
                continue
            args = " ".join(
                f"{k}=<{'|'.join(a.values) if a.type == 'enum' else f'{a.min:g}..{a.max:g}'}>"
                + (f"(default {a.default})" if a.default is not None else "")
                for k, a in spec.args.items())
            print(f"    {name:<10} {args}")

    def line(self, text: str) -> bool:
        """Handle one input line. False = quit."""
        for part in [p.strip() for p in text.split(";") if p.strip()]:
            word = part.split()[0].lower()
            if word in ("q", "quit", "exit"):
                return False
            if word in ("help", "?", "h"):
                self.help()
                continue
            if word == "status":
                self.status()
                continue
            if word == "estop":
                self.srv.freeze("stopped", "estop", latched=True)
                print("  E-STOP: frozen and latched. `resume` to clear.")
                continue
            try:
                name, args = self.parse(part)
            except ValueError as e:
                print(f"  ? {e}")
                return True
            if name not in self.srv.specs:
                print(f"  ? unknown command '{name}' (type help)")
                return True
            res = self.run(name, args)
            if res["state"] != "done":
                if len(text.split(";")) > 1:
                    print("  (chain stopped)")
                return True
        return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="nothing moves")
    ap.add_argument("-v", "--verbose", action="store_true", help="show server log lines")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING,
                        format="  %(name)s: %(message)s")
    pid = None if a.dry_run else other_server_running()
    if pid:
        print(f"The skill server is already running (pid {pid}). Stop it first (Ctrl+C in "
              "its terminal): only one program can drive the servos.")
        return 1

    cfg = load_config()
    srv = SkillServer(cfg, dry_run=a.dry_run)
    con = Console(srv)

    # Startup, as SkillServer.run() does it, minus MQTT (and the IMU, not fitted).
    srv.refresh_health()
    h = srv.health
    srv.jlog("startup", dry_run=srv.dry_run, pose=h.pose, servo_v_min=h.servo_v_min,
             claw=srv.claw.state if srv.claw else "not available",
             not_answering=h.not_answering, skills=sorted(srv.specs), source="console")
    if h.not_answering:
        srv.state, srv.reason = "fault", f"servos not answering: {h.not_answering}"

    def local_brain():                 # you are the brain: always "online"
        while not srv._quit.is_set():
            srv.brain_last = time.monotonic()
            srv._quit.wait(0.5)

    srv.brain_last = time.monotonic()
    srv._threads = [threading.Thread(target=srv.executor, name="executor", daemon=True)]
    for t in srv._threads + [threading.Thread(target=srv.monitor, daemon=True),
                             threading.Thread(target=local_brain, daemon=True)]:
        t.start()

    print("Rocky console" + (" (DRY RUN: nothing moves)" if a.dry_run else "") +
          ". Type help for commands; Ctrl+C = stop; q = quit.")
    if not srv.claw:
        print("  (claw not available: no hardware PWM on GPIO18)")
    if h.not_answering:
        print(f"  ! servos not answering: {h.not_answering}")
    con.status()
    try:
        while True:
            try:
                text = input("rocky> ").strip()
            except KeyboardInterrupt:
                print("\n  Ctrl+C: STOP (type q to quit)")
                con.stop()
                continue
            except EOFError:
                break
            if text and not con.line(text):
                break
    finally:
        legs = (cfg.get("shutdown") or {}).get("legs_to", "stand")
        print(f"Shutting down: releasing the claw and moving the legs to {legs} "
              "(Ctrl+C to stop and hold) ...")
        try:
            srv.shutdown()
        except KeyboardInterrupt:
            srv.gate.freeze("shutdown_abort")
            srv.robot.close()
            srv.shutdown_summary = "stopped by Ctrl+C; holding"
        print(f"Bye: {srv.shutdown_summary}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
