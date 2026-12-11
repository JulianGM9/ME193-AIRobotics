"""Check that the real Pi speaks CONTRACT v0.2 before a dry run. Never sends a motion skill.

    ../.venv/bin/python tools/pi_check.py              # real base ME193/q/Julian
    ../.venv/bin/python tools/pi_check.py --base Julian-test

Checks:
 1. a manifest the UNO Q's own parser accepts (and which motion skills it offers);
 2. a live heartbeat in v0.2 form ("v":1, state, latched);
 3. our signed brain heartbeats are accepted (heartbeat "brain_online" turns true, if the Pi reports it);
 4. a signed get_state comes back accepted -> started -> done in v0.2 form.
Uses the same shared secret as the board (ROBOT_KEY or board/llmagent/python/secrets/robot_key).
"""

import argparse
import json
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "board" / "llmagent" / "python"))

import paho.mqtt.client as mqtt                       # noqa: E402

from agent import config as cfg                       # noqa: E402
from agent import manifest as mf                      # noqa: E402
from agent.signing import load_key, sign              # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=cfg.NAME)
    a = ap.parse_args()
    base = f"ME193/q/{a.base}/robot"
    key = load_key()
    if key is None:
        sys.exit("no shared secret (ROBOT_KEY or board/llmagent/python/secrets/robot_key)")
    if len(key) < 32:
        print(f"WARNING: the secret is {len(key)} characters; the Pi requires at least 32")
    if key.startswith(b"TEMP-TEST-KEY"):
        print("WARNING: this is the throwaway test key, not the real shared secret: the Pi will reject signatures")

    msgs, lock = [], threading.Lock()
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"picheck-{uuid.uuid4().hex[:6]}",
                    protocol=mqtt.MQTTv5, transport="websockets")
    c.ws_set_options(path=cfg.BROKER_WS_PATH)

    def on_msg(cl, u, m):
        with lock:
            msgs.append((time.time(), m.topic.rsplit("/", 1)[-1], m.retain, m.payload))
    c.on_connect = lambda cl, u, f, r, p: cl.subscribe(f"{base}/#", qos=1)
    c.on_message = on_msg
    c.connect(cfg.BROKER_HOST, cfg.BROKER_PORT, keepalive=10)
    c.loop_start()
    ok = True

    def brain():
        while True:
            m = {"v": 1, "ts": int(time.time())}
            m["sig"] = sign(m, key)
            c.publish(f"{base}/brain_heartbeat", json.dumps(m, separators=(",", ":")))
            time.sleep(1)
    threading.Thread(target=brain, daemon=True).start()
    time.sleep(5)

    def last(sub, live=True):
        with lock:
            for t, s, r, p in reversed(msgs):
                if s == sub and (not live or not r):
                    return p
        return None

    print(f"== {base}")
    man = last("skills", live=False)
    if man is None:
        print("1 manifest: NONE retained on robot/skills"); ok = False
    else:
        try:
            v, skills, warns, hidden = mf.parse(man)
            print(f"1 manifest: OK version {v}; motion skills offered to the LLM: {[s.name for s in skills]}; "
                  f"query skills kept out: {hidden}" + (f"; warnings: {warns}" if warns else ""))
            if not skills:
                print("  (no motion skills: the LLM can't move the robot)"); ok = False
        except mf.ManifestError as e:
            print(f"1 manifest: REJECTED by the UNO Q parser: {e}\n  got: {man[:200]!r}"); ok = False
    hb = last("heartbeat")
    if hb is None:
        r = last("heartbeat", live=False)
        print(f"2 heartbeat: no LIVE heartbeat in 5 s (retained: {r[:120]!r})" if r else "2 heartbeat: none"); ok = False
    else:
        h = json.loads(hb)
        miss = [k for k in ("v", "state", "latched") if k not in h]
        print(f"2 heartbeat: state={h.get('state')} latched={h.get('latched')} reason={h.get('reason')!r} "
              f"dry_run={h.get('dry_run')}" + (f"  MISSING v0.2 fields {miss}" if miss else "  OK"))
        ok &= not miss
        if "brain_online" in h:
            print(f"3 brain heartbeat: brain_online={h['brain_online']}" + ("  OK" if h["brain_online"] else
                  "  NOT accepted (secret or format mismatch)"))
            ok &= bool(h["brain_online"])
    sid = str(uuid.uuid4())
    m = {"v": 1, "id": sid, "ts": int(time.time()), "skill": "get_state", "args": {}}
    m["sig"] = sign(m, key)
    t0 = time.time()
    c.publish(f"{base}/skill", json.dumps(m, separators=(",", ":")), qos=1)
    time.sleep(3)
    acks = []
    with lock:
        for t, s, r, p in msgs:
            if s == "ack" and t >= t0:
                try:
                    j = json.loads(p)
                except ValueError:
                    continue
                if j.get("id") == sid or (isinstance(j.get("body"), str) and sid in j["body"]):
                    acks.append(j)
    states = [x.get("state", f"(no 'state'; status={x.get('status')})") for x in acks]
    good = states[-1:] == ["done"] and all("v" in x for x in acks)
    print(f"4 signed get_state: acks {states}" + ("  OK" if good else "  NOT v0.2 / no done"))
    if acks and not good:
        print(f"  last ack: {json.dumps(acks[-1])[:200]}")
    ok &= good
    print("\nREADY for the dry run" if ok else "\nNOT READY: see above")
    c.loop_stop()


if __name__ == "__main__":
    main()
