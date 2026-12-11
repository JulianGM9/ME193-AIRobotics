"""Test publisher / measurement harness for the skill server.

Acts as a stand-in UNO Q: sends a signed brain heartbeat every second and
publishes skills, then checks the acks. Doubles as a reference implementation
of the signing scheme for the UNO Q team.

    python -m tools.skill_test_pub suite          # valid / invalid / unsigned / replay / ...
    python -m tools.skill_test_pub rtt -n 100     # command -> accepted round trip
    python -m tools.skill_test_pub estop -n 20    # estop -> skill stopped (needs a
                                                  #   server run with --selftest-skills)
    python -m tools.skill_test_pub send stand     # send ONE skill, print its acks
    python -m tools.skill_test_pub send sit --prefix ME193/q/Julian-test/

Results are printed and appended to logs/measurements.jsonl.
"""

from __future__ import annotations

import argparse
import json
import random
import secrets
import statistics
import sys
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt

from skillserver.contract import Topics, load_key, make_brain_heartbeat, make_skill, sign
from skillserver.skills import check_manifest

TERMINAL = ("done", "error", "rejected", "stopped")
from skillserver.server import ROOT, load_config


class Harness:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.t = Topics(cfg["mqtt"]["topic_prefix"])
        self.key = load_key(cfg["security"]["key_file"])
        self.acks: list[tuple[float, dict]] = []
        self.heartbeat: dict | None = None
        self.manifest: dict | None = None
        self._cv = threading.Condition()
        self.brain_on = threading.Event()
        self.brain_on.set()
        self._stop = threading.Event()
        m = cfg["mqtt"]
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                             client_id=f"rocky-test-{secrets.token_hex(3)}")
        self.c.on_message = self._on_message
        connected = threading.Event()
        self.c.on_connect = lambda *a: connected.set()
        self.c.connect(m["host"], m["port"], m["keepalive_s"])
        self.c.loop_start()
        if not connected.wait(10):
            sys.exit("could not connect to broker")
        self.c.subscribe([(self.t.ack, 1), (self.t.heartbeat, 0), (self.t.skills, 1)])
        threading.Thread(target=self._brain, daemon=True).start()
        time.sleep(1.5)

    def _brain(self):
        while not self._stop.is_set():
            if self.brain_on.is_set():
                self.c.publish(self.t.brain_heartbeat, make_brain_heartbeat(self.key))
            time.sleep(1)

    def _on_message(self, c, u, msg):
        now = time.perf_counter()
        try:
            d = json.loads(msg.payload)
        except ValueError:
            return
        with self._cv:
            if msg.topic == self.t.ack:
                self.acks.append((now, d))
            elif msg.topic == self.t.heartbeat:
                self.heartbeat = d
            elif msg.topic == self.t.skills:
                self.manifest = d
            self._cv.notify_all()

    def send(self, payload: bytes) -> float:
        t0 = time.perf_counter()
        self.c.publish(self.t.skill, payload, qos=1)
        return t0

    def skill(self, name, args=None, **kw) -> tuple[str, float]:
        cid = kw.pop("id", None) or secrets.token_hex(8)
        return cid, self.send(make_skill(self.key, name, args, id=cid, **kw))

    def wait(self, cid, statuses=TERMINAL, after=0.0, timeout=10.0):
        """First ack for `cid` (None = any id-less ack) with a status in `statuses`."""
        end = time.monotonic() + timeout
        with self._cv:
            while True:
                for t, a in self.acks:
                    if t > after and a.get("id") == cid and a.get("state") in statuses:
                        return t, a
                left = end - time.monotonic()
                if left <= 0:
                    return None, None
                self._cv.wait(left)

    def estop(self) -> float:
        t0 = time.perf_counter()
        self.c.publish(self.t.estop, json.dumps({"ts": time.time(), "source": "test"}), qos=1)
        return t0

    def close(self):
        self._stop.set()
        self.c.loop_stop()
        self.c.disconnect()


def record(kind: str, data: dict) -> None:
    p = ROOT / "logs" / "measurements.jsonl"
    p.parent.mkdir(exist_ok=True)
    with open(p, "a") as f:
        f.write(json.dumps({"ts": time.time(), "kind": kind, **data}) + "\n")


def stats(xs: list[float]) -> dict:
    xs = sorted(xs)
    return {"n": len(xs), "mean": round(statistics.mean(xs), 1),
            "median": round(statistics.median(xs), 1),
            "p95": round(xs[min(len(xs) - 1, int(0.95 * len(xs)))], 1),
            "max": round(xs[-1], 1), "min": round(xs[0], 1)}


# ---- suite --------------------------------------------------------------------
def suite(h: Harness) -> int:
    """Contract v0.2 behaviour. Motion tests need a --dry-run --selftest-skills server."""
    results = []
    selftest = "selftest_sweep"

    def check(name, ok, got=""):
        results.append(ok)
        print(f"  [{'PASS' if ok else 'FAIL'}] {name:<44} {got}")

    def expect(name, cid, after, want_state, want_reason=None, timeout=10):
        _, a = h.wait(cid, TERMINAL, after, timeout)
        got = None if a is None else (a["state"], a.get("reason"))
        ok = a is not None and a["state"] == want_state and (
            want_reason is None or a.get("reason") == want_reason
            or (isinstance(want_reason, tuple) and a.get("reason") in want_reason))
        check(name, ok, f"want {want_state}/{want_reason}  got {got}")
        return a

    m = h.manifest or {}
    names = [x.get("name") for x in m.get("skills", [])] if isinstance(m.get("skills"), list) else None
    print("manifest skills:", names if names is not None else f"MISSING/FOREIGN: {m}")
    check("manifest is v0.2 (v:1, skills list)", m.get("v") == 1 and names is not None)
    if names is not None:
        probs = check_manifest(m)
        check("manifest within v0.2 limits", not probs, "; ".join(probs))
        check("stop/resume not listed", "stop" not in names and "resume" not in names)
    hb = h.heartbeat or {}
    print("heartbeat:", hb)
    check("heartbeat v0.2 fields", all(k in hb for k in
          ("v", "ts", "state", "latched", "reason", "skill", "id", "pose", "battery_v")))
    if hb.get("state") != "idle":   # leftover from an earlier run
        cid, t = h.skill("resume")
        h.wait(cid, TERMINAL, t)
        print("  (reset server to idle first)")

    cid, t = h.skill("get_state")
    a = expect("valid get_state", cid, t, "done")
    if a:
        n = len(json.dumps(a))
        check("get_state ack <= 2 KB", n <= 2048, f"{n} bytes")
    cid, t = h.skill("read_imu")
    has_imu = bool((h.heartbeat or {}).get("imu"))
    expect("read_imu (rejected no_imu if none)", cid, t,
           "done" if has_imu else "rejected", None if has_imu else "no_imu")

    msg = {"v": 1, "id": "unsig1", "ts": int(time.time()), "skill": "get_state", "args": {}}
    t = h.send(json.dumps({**msg, "sig": "0" * 64}).encode())
    expect("bad signature", "unsig1", t, "rejected", "bad_sig")
    t = h.send(json.dumps({**msg, "id": "unsig2"}).encode())
    expect("no signature", "unsig2", t, "rejected", "bad_sig")
    t = h.send(make_skill(b"x" * 64, "get_state", id="wrongkey"))
    expect("signed with the wrong key", "wrongkey", t, "rejected", "bad_sig")
    m2 = {"v": 1, "id": "tamper1", "ts": int(time.time()), "skill": "get_state", "args": {}}
    m2["sig"] = sign(h.key, m2)
    m2["args"] = {"x": 1}
    t = h.send(json.dumps(m2).encode())
    expect("tampered after signing", "tamper1", t, "rejected", "bad_sig")
    m3 = {"v": 2, "id": "badv1", "ts": int(time.time()), "skill": "get_state", "args": {}}
    m3["sig"] = sign(h.key, m3)
    t = h.send(json.dumps(m3).encode())
    expect("wrong version v:2", "badv1", t, "rejected", "bad_format")
    t = h.send(b"{not json")
    expect("malformed JSON", None, t, "rejected", "bad_format")
    t = h.send(make_skill(h.key, "get_state", {"pad": "x" * 2100}, id="big1"))
    expect("payload over 2 KB", "big1", t, "rejected", "bad_format")

    rid = "dup-" + secrets.token_hex(4)
    env = make_skill(h.key, "get_state", id=rid)
    t = h.send(env)
    t_done, _ = h.wait(rid, ("done",), t)
    check("duplicate: first copy done", t_done is not None)
    h.send(env)
    _, a = h.wait(rid, TERMINAL + ("accepted", "started"), t_done or t, timeout=2.5)
    check("duplicate of accepted id ignored (no ack)", a is None, f"got {a}")
    rid2 = "rep-" + secrets.token_hex(4)
    env2 = make_skill(h.key, "get_state", {"x": 1}, id=rid2)
    t = h.send(env2)
    expect("bad args (id recorded)", rid2, t, "rejected", "bad_args")
    t = h.send(env2)
    expect("same id again -> replay", rid2, h.wait(rid2, ("rejected",))[0] or t, "rejected", "replay")

    cid, t = h.skill("get_state", ts=int(time.time()) - 60)
    expect("expired (ts 60 s old)", cid, t, "rejected", "expired")
    cid, t = h.skill("get_state", ts=int(time.time()) + 60)
    expect("future ts (+60 s)", cid, t, "rejected", "expired")
    cid, t = h.skill("get_state", ts=int(time.time()) - 8)
    expect("ts 8 s old is accepted", cid, t, "done")
    cid, t = h.skill("fly")
    expect("unknown skill", cid, t, "rejected", "unknown_skill")
    cid, t = h.skill("get_state", {"x": 1})
    expect("unexpected arg", cid, t, "rejected", "bad_args")
    cid, t = h.skill("resume")
    expect("resume while idle", cid, t, "rejected", "wrong_state")

    cid, t = h.skill(selftest, {"cycles": 99})
    a = expect("out-of-range arg (cycles 99)", cid, t, "rejected", ("bad_args", "unknown_skill"))
    if not (a is not None and a.get("reason") == "bad_args"):
        print("  (server not started with --selftest-skills: skipping motion tests)")
    else:
        cid, t = h.skill(selftest, {"cycles": 1})
        _, st = h.wait(cid, ("started",), t)
        check("started carries max_duration_s", bool(st) and st.get("max_duration_s") == 40,
              f"{st}")
        a = expect("selftest_sweep 1 cycle", cid, t, "done", timeout=20)
        check("done carries result", a is not None and isinstance(a.get("result"), dict))

        cid, t = h.skill(selftest, {"cycles": 10})
        h.wait(cid, ("started",), t)
        cid2, t2 = h.skill("get_state")
        expect("get_state while executing", cid2, t2, "done")
        cid3, t3 = h.skill(selftest, {"cycles": 1})
        expect("second motion skill -> busy", cid3, t3, "rejected", "busy")
        time.sleep(0.5)
        cid4, t4 = h.skill("stop")
        expect("stop", cid4, t4, "done")
        expect("running skill ends: stopped/stop", cid, t, "stopped", "stop")
        time.sleep(1.2)
        hb = h.heartbeat or {}
        check("heartbeat stopped, latched false", hb.get("state") == "stopped"
              and hb.get("latched") is False, f"{hb.get('state')} latched={hb.get('latched')}")
        cid, t = h.skill(selftest, {"cycles": 1})
        expect("motion after stop (no latch)", cid, t, "done", timeout=20)

        h.estop()
        time.sleep(1.2)
        hb = h.heartbeat or {}
        check("estop: heartbeat stopped, latched true", hb.get("state") == "stopped"
              and hb.get("latched") is True and hb.get("reason") == "estop",
              f"{hb.get('state')} latched={hb.get('latched')} reason={hb.get('reason')}")
        cid, t = h.skill(selftest, {"cycles": 1})
        expect("motion while e-stopped", cid, t, "rejected", "estopped")
        cid, t = h.skill("resume")
        expect("signed resume", cid, t, "done")
        cid, t = h.skill(selftest, {"cycles": 1})
        expect("motion after resume", cid, t, "done", timeout=20)

        h.brain_on.clear()
        print("  (pausing brain heartbeat 4 s)")
        time.sleep(4)
        cid, t = h.skill(selftest, {"cycles": 1})
        expect("motion while brain offline", cid, t, "rejected", "brain_offline")
        h.brain_on.set()
        time.sleep(1.5)
        cid, t = h.skill(selftest, {"cycles": 10})
        h.wait(cid, ("started",), t)
        h.brain_on.clear()
        print("  (brain heartbeat stops mid-skill)")
        expect("brain lost mid-skill -> stopped", cid, t, "stopped", "brain_offline", timeout=15)
        h.brain_on.set()
        time.sleep(1.5)

    passed = sum(results)
    print(f"\n{passed}/{len(results)} passed")
    record("suite_v02", {"passed": passed, "total": len(results)})
    return 0 if passed == len(results) else 1


# ---- measurements ---------------------------------------------------------------
def rtt(h: Harness, n: int) -> int:
    xs = []
    for _ in range(n):
        cid, t0 = h.skill("get_state")
        t1, a = h.wait(cid, ("accepted", "rejected"), t0)
        if a and a["state"] == "accepted":
            xs.append((t1 - t0) * 1000)
        time.sleep(0.1)
    s = stats(xs)
    print(f"command -> accepted round trip (ms, via {h.cfg['mqtt']['host']}): {s}  "
          f"lost {n - len(xs)}")
    record("rtt_accepted_ms", {**s, "lost": n - len(xs), "broker": h.cfg["mqtt"]["host"]})
    return 0


def estop(h: Harness, n: int) -> int:
    xs = []
    for i in range(n):
        cid, t = h.skill("selftest_sweep", {"cycles": 20})
        a = h.wait(cid, ("started", "rejected"), t)[1]
        if a is None or a["state"] != "started":
            print("  selftest_sweep refused; run the server with --dry-run --selftest-skills")
            return 1
        time.sleep(random.uniform(0.3, 1.5))
        te = h.estop()
        t1, a = h.wait(cid, TERMINAL, te)
        if a and a.get("reason") == "estop":
            xs.append((t1 - te) * 1000)
        rid, rt = h.skill("resume")
        h.wait(rid, TERMINAL, rt)
        time.sleep(0.3)
    s = stats(xs)
    print(f"estop publish -> running skill acked as stopped (ms, includes 2 broker hops): {s}")
    print("Pi-side estop handling time is in logs/skillserver.jsonl (event 'estop', pi_ms; "
          "event 'freeze', bus_wait_ms).")
    record("estop_to_ack_ms", s)
    return 0


def send_one(h: Harness, name: str, args: dict) -> int:
    """Act as the UNO Q for one skill: send it signed, print every ack until done/error."""
    hb = h.heartbeat or {}
    print(f"Robot: state {hb.get('state', '?')}, pose {hb.get('pose', '?')}, "
          f"servos {hb.get('servo_v_min', '?')} V, dry_run {hb.get('dry_run', '?')}")
    cid, t0 = h.skill(name, args)
    print(f"Sent {name} {args} (id {cid})")
    seen, timeout = 0, 60.0
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with h._cv:
            mine = [(t, a) for t, a in h.acks if a.get("id") == cid]
            for t, a in mine[seen:]:
                extra = {k: v for k, v in a.items() if k not in ("v", "id", "state")}
                print(f"  +{(t - t0) * 1000:7.0f} ms  {a['state']:<9} {json.dumps(extra)}")
                if a["state"] in TERMINAL:
                    return 0 if a["state"] == "done" else 1
            seen = len(mine)
            h._cv.wait(0.5)
    print(f"No final ack within {timeout:.0f} s.")
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["suite", "rtt", "estop", "send"])
    ap.add_argument("skill", nargs="?", help="send mode: skill name, e.g. stand")
    ap.add_argument("--args", default="{}", help='send mode: JSON args, e.g. \'{"leg": 2}\'')
    ap.add_argument("--prefix", help="topic prefix override, e.g. ME193/q/Julian-test/")
    ap.add_argument("-n", type=int, default=20)
    a = ap.parse_args()
    cfg = load_config()
    if a.prefix:
        cfg["mqtt"]["topic_prefix"] = a.prefix
    if a.mode == "send" and not a.skill:
        ap.error("send needs a skill name, e.g. send stand")
    h = Harness(cfg)
    try:
        return {"suite": lambda: suite(h), "rtt": lambda: rtt(h, a.n),
                "estop": lambda: estop(h, a.n),
                "send": lambda: send_one(h, a.skill, json.loads(a.args))}[a.mode]()
    finally:
        h.close()


if __name__ == "__main__":
    sys.exit(main())
