"""The finger-code lock on the computer, with simulated hardware (Phase 5).

Run from midterm2/:
  ../.venv/bin/python scripts/lock_app.py          # webcam + model
  ../.venv/bin/python scripts/lock_app.py --keys   # no webcam: keys 0-5 / n stand in for what the network sees
  add --midi to play confirmed digits in GarageBand (configs/midi.yaml), through a MIDI source "Finger Lock"

Keys (click the window first):  SPACE  the lock's button    q / Esc  quit
  --keys only:  0-5  "the network sees this many fingers" (held until another key)   n  empty paper
Every attempt is appended to logs/attempts.jsonl.
"""
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from handlock.camera import find_external, load_rig, open_capture
from handlock.hardware import SimHardware
from handlock.infer import Classifier, check_rig
from handlock.lockfsm import FAIL, LOCKOUT, UNLOCKED, Lock, LockConfig

ROOT = Path(__file__).resolve().parents[1]
LOCK_YAML = ROOT / "configs" / "lock.yaml"
ATTEMPTS = ROOT / "logs" / "attempts.jsonl"
GREEN, ORANGE, RED, WHITE = (0, 200, 0), (0, 165, 255), (60, 60, 255), (255, 255, 255)


def load_lock_config():
    if not LOCK_YAML.exists():
        raise SystemExit("No configs/lock.yaml yet. Create it and set your code:\n"
                         "  cp configs/lock.example.yaml configs/lock.yaml\n"
                         "scripts/choose_code.py shows which digits the network reads most reliably.")
    raw = yaml.safe_load(LOCK_YAML.read_text())
    try:
        return LockConfig.from_dict(raw), raw.get("servo", {})
    except ValueError as e:
        raise SystemExit(f"configs/lock.yaml: {e}")


def logger(path):
    path.parent.mkdir(exist_ok=True)

    def log(record):
        record = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), **record}
        with path.open("a") as f:
            f.write(json.dumps(record) + "\n")
        print(f"attempt: {record['result']}  ({record['duration_s']} s, "
              + ", ".join(f"{d['digit']} @ {d['mean_conf']:.0%}" for d in record["digits"]) + ")")
    return log


class KeyboardCamera:
    """--keys: no webcam or model. The last key pressed (0-5, n) is what the "network" sees, at full confidence."""
    classes = ["none", "0", "1", "2", "3", "4", "5"]

    def __init__(self):
        self.label = "none"

    def key(self, k):
        if k == ord("n"):
            self.label = "none"
        elif ord("0") <= k <= ord("5"):
            self.label = chr(k)

    def read(self):
        time.sleep(1 / 30)
        frame = np.full((720, 1280, 3), 235, np.uint8)
        cv2.putText(frame, "keyboard mode: 0-5 = fingers, n = empty paper", (30, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.1,
                    (60, 60, 60), 2)
        return True, frame

    def __call__(self, frame):
        return np.eye(len(self.classes))[self.classes.index(self.label)], None, None

    def release(self):
        pass


def main():
    cfg, servo = load_lock_config()
    rig = load_rig()
    if "--keys" in sys.argv:
        clf = cap = KeyboardCamera()
    else:
        clf = Classifier(rig["roi"])
        check_rig(rig, clf.prep)
        cap = open_capture(find_external(rig["name"]))
    events = lambda event: None
    if "--midi" in sys.argv:
        from handlock.midi import MidiOut
        from handlock.music import EventPlayer, load_music, music_out_is_iac
        events = EventPlayer(load_music(), MidiOut(iac=music_out_is_iac(sys.argv)))
        print(f'MIDI: playing confirmed digits on "{events.out.name}" (configs/midi.yaml)')
    hw = SimHardware(servo.get("locked_deg", 0), servo.get("open_deg", 90))
    lock = Lock(cfg, hw, logger(ATTEMPTS), events)
    print(f"lock ready: hold {cfg.hold_frames} frames at >= {cfg.threshold:.0%}; attempts log to {ATTEMPTS}")

    t_prev = time.monotonic()
    while True:
        ok, frame = cap.read()
        if not ok:
            print("Frame grab failed - was the webcam unplugged?")
            break
        probs, _, _ = clf(frame)
        top = int(probs.argmax())
        label, conf = clf.classes[top], float(probs[top])
        now = time.monotonic()
        lock.step(now, label, conf, hw.button())
        hw.tick(now - t_prev)
        t_prev = now

        view = frame.copy()
        rx, ry, rw, rh = rig["roi"]
        color = GREEN if conf >= cfg.threshold else ORANGE
        cv2.rectangle(view, (rx, ry), (rx + rw - 1, ry + rh - 1), color, 4)
        cv2.putText(view, f"network: {label} {conf:.0%}", (30, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.1, color, 3)
        state_color = {UNLOCKED: GREEN, FAIL: RED, LOCKOUT: RED}.get(lock.state, WHITE)
        cv2.putText(view, lock.status(now), (30, view.shape[0] - 30), cv2.FONT_HERSHEY_SIMPLEX, 1.1, state_color, 3)
        view = cv2.resize(view, (960, 540), interpolation=cv2.INTER_AREA)
        cv2.imshow("finger-code lock (external webcam)", np.hstack([view, hw.render(540, 360)]))

        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), 27):
            break
        if key == ord(" "):
            hw.press()
        elif isinstance(clf, KeyboardCamera):
            clf.key(key)

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
