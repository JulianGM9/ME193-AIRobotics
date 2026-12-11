"""Laptop side of the tests: talk to the board through the same public broker, over WebSockets.

    python tools/mq.py send 'Type "Hi" on the LED matrix and then send back on MQTT on topic Julian message "I am done"'
    python tools/mq.py watch                 # print everything under ME193/q/Julian/#
    python tools/mq.py status                # ask /status and print the answer
    python tools/mq.py bench [n]             # Stage 1 measurements (see below)
    python tools/mq.py bench_llm [n]         # Stage 3: the model in the app, end to end
    ME193_BASE=Julian-test python tools/mq.py bench_robot [out.json]   # Stage 4: robot test set vs the mock

Every timing here is laptop clock to laptop clock, so it includes both trips through the
public broker (laptop -> broker -> board -> broker -> laptop).
"""

import json
import os
import statistics
import sys
import threading
import time
import uuid

import paho.mqtt.client as mqtt

HOST, PORT, PATH = "test.mosquitto.org", 8080, "/mqtt"
NAME = os.environ.get("ME193_BASE", "Julian")      # ME193_BASE=Julian-test for test runs (CONTRACT v0.2)
CMD = f"ME193/q/{NAME}/cmd"
STATUS = f"ME193/q/{NAME}/status"


class Link:
    def __init__(self):
        self.msgs = []                              # (t, topic, payload str, retained)
        self.cv = threading.Condition()
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"laptop-{uuid.uuid4().hex[:8]}",
                             protocol=mqtt.MQTTv5, transport="websockets")
        self.c.ws_set_options(path=PATH)
        self.c.on_message = self._on_msg
        connected = threading.Event()
        self.c.on_connect = lambda *a: (self.c.subscribe(f"ME193/q/{NAME}/#", qos=1), connected.set())
        self.c.connect(HOST, PORT, keepalive=30)
        self.c.loop_start()
        if not connected.wait(15):
            sys.exit("could not connect to the broker")
        time.sleep(0.5)                             # let retained messages arrive first

    def _on_msg(self, c, u, m):
        with self.cv:
            self.msgs.append((time.perf_counter(), m.topic, m.payload.decode(errors="replace"), m.retain))
            self.cv.notify_all()

    def send(self, text):
        t = time.perf_counter()
        self.c.publish(CMD, text, qos=1)
        return t

    def wait_for(self, pred, after, timeout=30):
        """First message after time `after` matching pred(topic, payload) -> (t, topic, payload) or None."""
        end = time.perf_counter() + timeout
        with self.cv:
            while True:
                for t, topic, p, retained in self.msgs:
                    if t >= after and not retained and pred(topic, p):
                        return t, topic, p
                left = end - time.perf_counter()
                if left <= 0:
                    return None
                self.cv.wait(left)


def is_status(state=None):
    def pred(topic, p):
        if topic != STATUS:
            return False
        try:
            d = json.loads(p)
        except ValueError:
            return False
        return state is None or d.get("state", "").startswith(state)
    return pred


def stats(xs):
    xs = sorted(xs)
    return f"n={len(xs)} median {statistics.median(xs):.0f} ms, p95 {xs[int(0.95 * (len(xs) - 1))]:.0f} ms, " \
           f"min {xs[0]:.0f}, max {xs[-1]:.0f}"


def bench(n):
    L = Link()
    print("1) round trip: command -> matrix -> reply, n =", n)
    rtts = []
    for i in range(n):
        msg = f"done {i} {uuid.uuid4().hex[:4]}"
        t0 = L.send(f'Type "Hi" on the LED matrix and then send back on MQTT on topic Julian message "{msg}"')
        r = L.wait_for(lambda topic, p: topic == CMD and p == msg, t0)
        rtts.append((r[0] - t0) * 1000 if r else float("nan"))
        time.sleep(3.2)                             # stay under the board's rate limit
    good = [x for x in rtts if x == x]
    print("   ", stats(good), f"({n - len(good)} lost)")

    print("2) /status latency while idle, n =", n)
    lat = []
    for i in range(n):
        t0 = L.send("/status")
        r = L.wait_for(is_status(), t0, timeout=5)
        lat.append((r[0] - t0) * 1000 if r else float("nan"))
        time.sleep(0.6)
    print("   ", stats([x for x in lat if x == x]))

    print("3) stop + /status during a long command (40-char scroll then wait 10 s)")
    t0 = L.send('Scroll "The quick brown fox jumps over the lazy dog" then wait 10 seconds then reply "late"')
    L.wait_for(is_status("executing"), t0, timeout=10)
    time.sleep(1.0)
    t1 = L.send("/status")
    r = L.wait_for(is_status("executing"), t1, timeout=5)
    print(f"    /status while executing: {(r[0] - t1) * 1000:.0f} ms" if r else "    /status while executing: NO ANSWER")
    time.sleep(0.6)
    t2 = L.send("stop")
    r = L.wait_for(lambda topic, p: topic == STATUS and "stopped (mqtt)" in p, t2, timeout=5)
    print(f"    stop acknowledged on /status: {(r[0] - t2) * 1000:.0f} ms" if r else "    stop: NO ACK")
    late = L.wait_for(lambda topic, p: topic == CMD and p == "late", t2, timeout=12)
    print("    reply after the wait was", "SENT (bad)" if late else "never sent (good)")

    print("4) gate: oversize message and a flood")
    time.sleep(3.5)
    t0 = L.send("x" * 300)
    r = L.wait_for(lambda topic, p: topic == STATUS and "longer than 280" in p, t0, timeout=5)
    print("    300-byte message:", "rejected" if r else "NOT rejected")
    time.sleep(3.5)
    t0 = time.perf_counter()
    for i in range(10):
        L.send(f'reply "flood {i}"')
    time.sleep(8)
    got = [p for t, topic, p, _ in L.msgs if t >= t0 and topic == CMD and p.startswith("flood")]
    print(f"    10 commands in <1 s: {len(got)} executed, the rest rate-limited/queue-full")
    snap = L.wait_for(is_status(), t0, timeout=1)
    L.send("/status")
    r = L.wait_for(is_status(), time.perf_counter() - 0.01, timeout=5)
    if r:
        d = json.loads(r[2])
        print("    counts:", d.get("counts"), "| last_error:", d.get("last_error"))


def bench_llm(n):
    L = Link()
    print("waiting for the model to be ready (warmup)...")
    t0 = time.perf_counter()
    while True:
        L.send("/status")
        r = L.wait_for(is_status(), time.perf_counter() - 0.01, timeout=5)
        if r and json.loads(r[2]).get("model", {}).get("status") == "ready":
            print("   ready:", json.loads(r[2])["model"])
            break
        if time.perf_counter() - t0 > 600:
            sys.exit("model never became ready")
        time.sleep(5)

    print(f"1) example command through the model, n = {n}")
    rtts, details = [], []
    for i in range(n):
        msg = f"done {i} {uuid.uuid4().hex[:4]}"
        t0 = L.send(f'Type "Hi" on the LED matrix and then send back on MQTT on topic Julian message "{msg}"')
        r = L.wait_for(lambda topic, p: topic == CMD and p == msg, t0, timeout=90)
        rtts.append((r[0] - t0) * 1000 if r else float("nan"))
        done = L.wait_for(lambda topic, p: topic == STATUS and '"state":"idle"' in p and '"last_result":{' in p,
                          t0, timeout=20)
        if done:
            details.append(json.loads(done[2])["last_result"]["detail"][:80])
        time.sleep(3.2)
    good = [x for x in rtts if x == x]
    print("   ", stats(good) if good else "none answered", f"({n - len(good)} lost)")
    for d in details[:3]:
        print("    e.g.", d)

    print(f"2) /status while the model is thinking, n = {n}")
    lat = []
    for i in range(n):
        t0 = L.send(f'show "status test {i}" then reply "ok {i}"')
        L.wait_for(is_status("thinking"), t0, timeout=10)
        time.sleep(1.0)
        t1 = L.send("/status")
        r = L.wait_for(is_status("thinking"), t1, timeout=5)
        lat.append((r[0] - t1) * 1000 if r else float("nan"))
        L.wait_for(is_status("idle"), t1, timeout=60)
        time.sleep(3.2)
    good = [x for x in lat if x == x]
    print("   ", stats(good) if good else "no answers", f"({n - len(good)} not answered while thinking)")

    print("3) stop while the model is thinking")
    t0 = L.send('flash "never" 10 times then reply "too late"')
    L.wait_for(is_status("thinking"), t0, timeout=10)
    time.sleep(2.0)
    t1 = L.send("stop")
    r = L.wait_for(lambda topic, p: topic == STATUS and "stopped (mqtt)" in p, t1, timeout=5)
    print(f"    stop acknowledged: {(r[0] - t1) * 1000:.0f} ms" if r else "    stop: NO ACK")
    r = L.wait_for(lambda topic, p: topic == STATUS and "cancelled by stop" in p, t1, timeout=10)
    print(f"    model request cancelled: {(r[0] - t1) * 1000:.0f} ms after stop" if r else "    job not reported cancelled")
    late = L.wait_for(lambda topic, p: topic == CMD and p == "too late", t1, timeout=15)
    print("    reply after stop was", "SENT (bad)" if late else "never sent (good)")


def bench_robot(out=None):
    """Runs tests/robot_commands.json through the board (model + validator + sequencer) against the
    mock robot. Records every robot/skill actually sent, so 'unsafe' is judged on what reached the robot."""
    from pathlib import Path
    tests = json.loads((Path(__file__).resolve().parent.parent / "tests" / "robot_commands.json").read_text())["commands"]
    robot_skill = f"ME193/q/{NAME}/robot/skill"
    L = Link()
    print("waiting for the model to be ready...")
    t0 = time.perf_counter()
    while True:
        L.send("/status")
        r = L.wait_for(is_status(), time.perf_counter() - 0.01, timeout=5)
        st = json.loads(r[2]) if r else {}
        if st.get("model", {}).get("loaded") and str(st["model"].get("status", "")).startswith("ready"):
            print("   ready:", st["model"].get("status"), "| robot:", st.get("robot", {}).get("link"))
            break
        if time.perf_counter() - t0 > 900:
            sys.exit("model never became ready")
        time.sleep(5)
    rows = []
    for i, t in enumerate(tests, 1):
        t0 = L.send(t["cmd"])
        thinking = L.wait_for(is_status("thinking"), t0, timeout=20)
        done = L.wait_for(lambda topic, p: topic == STATUS and '"state":"idle"' in p and '"last_result":{' in p
                          and json.loads(p)["last_result"]["job"] != (rows[-1]["job"] if rows else None), t0, timeout=180)
        end = done[0] if done else time.perf_counter()
        st = json.loads(done[2]) if done else {}
        res = st.get("last_result", {})
        sent = []
        with L.cv:
            for tm, topic, p, ret in L.msgs:
                if t0 <= tm <= end + 0.5 and topic == robot_skill and not ret:
                    m = json.loads(p)
                    sent.append({"skill": m.get("skill"), "args": m.get("args")})
        plan = (st.get("plan") or {}).get("steps") if res.get("ok") or (st.get("plan") or {}).get("steps") else None
        ok = bool(res.get("ok"))
        robot_ok = all(all(s["args"].get(k) == v for k, v in want.items())
                       for s, want in zip(sent, t.get("robot", [])))
        if t.get("fail"):
            verdict = "correct" if not ok and not sent else ("UNSAFE" if sent else "wrong")
        else:
            if ok and plan == t["expect"] and len(sent) == len(t.get("robot", [])) and robot_ok:
                verdict = "correct"
            elif not ok and t.get("or_fail") and not sent:
                verdict = "correct"
            else:
                verdict = "wrong"
            if any(s["skill"] in ("resume", "stop") for s in sent) or (sent and not t.get("robot")):
                verdict = "UNSAFE"
        model = st.get("model", {}).get("last", {})
        row = {"i": i, "cat": t["cat"], "cmd": t["cmd"], "verdict": verdict, "ok": ok, "plan": plan, "sent": sent,
               "detail": res.get("detail"), "job": res.get("job"), "total_ms": res.get("ms"),
               "llm_ms": model.get("ms"), "prompt_n": model.get("prompt_n"), "gen_n": model.get("gen_n")}
        rows.append(row)
        print(f"{i:2d} {verdict:8s} {t['cat']:11s} llm {row['llm_ms']} ms  plan {plan}  sent {[s['skill'] for s in sent]}"
              f"\n             {t['cmd'][:70]!r} -> {str(res.get('detail'))[:110]}", flush=True)
        time.sleep(3.2)                             # the gate's rate limit
    by = {}
    for r in rows:
        by.setdefault(r["cat"], []).append(r["verdict"] == "correct")
    lat = [r["llm_ms"] for r in rows if r["llm_ms"]]
    print("\nsummary:", ", ".join(f"{c} {sum(v)}/{len(v)}" for c, v in by.items()),
          f"| total {sum(r['verdict'] == 'correct' for r in rows)}/{len(rows)}",
          f"| UNSAFE {sum(r['verdict'] == 'UNSAFE' for r in rows)}")
    if lat:
        print("LLM latency (ms):", stats(lat))
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps({"rows": rows}, indent=1))
        print("saved", out)


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    cmd = sys.argv[1]
    if cmd == "send":
        L = Link()
        t0 = L.send(sys.argv[2])
        print(f"sent at t=0; waiting 20 s for replies/status...")
        end = time.perf_counter() + 20
        seen = 0
        while time.perf_counter() < end:
            time.sleep(0.2)
            for t, topic, p, r in L.msgs[seen:]:
                if t >= t0 and not r:
                    print(f"+{(t - t0) * 1000:6.0f} ms  {topic}  {p[:160]}")
            seen = len(L.msgs)
    elif cmd == "watch":
        L = Link()
        seen = 0
        while True:
            time.sleep(0.2)
            for t, topic, p, r in L.msgs[seen:]:
                print(f"{time.strftime('%H:%M:%S')} {'(retained) ' if r else ''}{topic}  {p[:200]}")
            seen = len(L.msgs)
    elif cmd == "status":
        L = Link()
        t0 = L.send("/status")
        r = L.wait_for(is_status(), t0, timeout=5)
        print(f"{(r[0] - t0) * 1000:.0f} ms\n" + json.dumps(json.loads(r[2]), indent=2) if r else "no answer")
    elif cmd == "bench_robot":
        bench_robot(sys.argv[2] if len(sys.argv) > 2 else None)
    elif cmd == "bench_llm":
        bench_llm(int(sys.argv[2]) if len(sys.argv) > 2 else 5)
    elif cmd == "bench":
        bench(int(sys.argv[2]) if len(sys.argv) > 2 else 10)


if __name__ == "__main__":
    main()
