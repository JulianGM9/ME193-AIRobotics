"""Finger-code lock - UNO Q Linux side (Phase 6, DECISIONS.md D32-D34).

  webcam (V4L2) -> handlock/preprocess.py -> models/model.onnx (onnxruntime; NumPy fallback)
               -> handlock/lockfsm.py -> BoardHardware --Bridge--> sketch: LED matrix, servo; button -> here
                                      -> EventServer (TCP 5005) --Wi-Fi--> Mac: GarageBand notes (D36)

preprocess.py, lockfsm.py and matrix.py are the exact files the Mac uses; scripts/deploy_board.sh copies them
here with the model, configs/lock.yaml and configs/camera.json. Every attempt is appended to data/attempts.jsonl
and a performance line to data/perf.jsonl every PERF_EVERY_S (pull them with adb). The image behind each confirmed
or deleted digit goes to data/snaps/ (newest SNAPS_KEEP kept), to see what the network saw when it got one wrong.
"""
import time

T_START = time.monotonic()  # before the heavy imports, so startup time includes them

import json
from pathlib import Path

import cv2
import numpy as np
import yaml
from arduino.app_utils import App, Bridge

from handlock import matrix
from handlock.camera import CameraError, find_external_linux, load_rig, open_capture_linux
from handlock.events import EventServer
from handlock.hardware import BoardHardware
from handlock.lockfsm import Lock, LockConfig
from handlock.portable import Classifier

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
SNAPS = DATA / "snaps"
SNAPS.mkdir(parents=True, exist_ok=True)
PERF_EVERY_S = 10.0
SNAPS_KEEP = 200


def append(path, record):
    with path.open("a") as f:
        f.write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"), **record}) + "\n")


def log_attempt(record):
    append(DATA / "attempts.jsonl", record)
    print(f"[lock] attempt: {record['result']} ({record['duration_s']} s, "
          + ", ".join(f"{d['digit']} @ {d['mean_conf']:.0%}" for d in record["digits"]) + ")", flush=True)


raw = yaml.safe_load((HERE / "configs" / "lock.yaml").read_text())
cfg, servo_cfg = LockConfig.from_dict(raw), raw.get("servo", {})
rig = load_rig()
clf = Classifier(HERE / "models", rig["roi"])
print(f"[lock] model: {clf.net.name}, input {clf.input_wh}, box {rig['aspect']} {rig['roi']}", flush=True)
hw = BoardHardware(Bridge, servo_cfg.get("locked_deg", 0), servo_cfg.get("open_deg", 90))
events = EventServer(5005, log=lambda m: print(m, flush=True))  # scripts/midi_bridge.py on the Mac listens here
last_stored = None  # the stored image of the frame being processed


def on_event(event):
    """Pass lock events to listeners; save the image behind each digit (stored size, what the network judged)."""
    events.send(event)
    if event["type"] in ("digit", "delete") and last_stored is not None:
        name = f"{time.strftime('%Y%m%d_%H%M%S')}_{event['type']}{event['k']}_{event['digit']}.png"
        cv2.imwrite(str(SNAPS / name), last_stored)
        for old in sorted(SNAPS.glob("*.png"))[:-SNAPS_KEEP]:
            old.unlink()


lock = Lock(cfg, hw, log_attempt, on_event)
cap = None
NO_CAMERA = matrix.text("?")  # "?" while the webcam is missing; the lock icon means ready


def connect_camera():
    """Find and open the webcam; on failure show "?" on the matrix and let loop() retry."""
    global cap
    try:
        cam = find_external_linux()
        cap = open_capture_linux(cam)
    except CameraError as e:
        print(f"[lock] {e}", flush=True)
        hw.show(NO_CAMERA)
        hw.refresh(time.monotonic())
        time.sleep(3)
        return
    print(f"[lock] camera: /dev/video{cam.index} {cam.name}", flush=True)
    ok, first = cap.read()
    cv2.imwrite(str(DATA / "first_frame.jpg"), first)  # to compare the board's view with the Mac's
    lock._shown = None  # make the next step() redraw the lock's own frame


perf = {"frames": 0, "grab_ms": [], "infer_ms": [], "since": time.monotonic(), "first_pred": None, "last": None}


def loop():
    global cap, last_stored
    if cap is None:
        return connect_camera()
    t0 = time.perf_counter()
    ok, frame = cap.read()
    if not ok:
        print("[lock] frame grab failed - is the webcam still plugged in?", flush=True)
        cap.release()
        cap = None
        return
    t1 = time.perf_counter()
    probs, last_stored, _ = clf(frame)
    t2 = time.perf_counter()
    top = int(probs.argmax())
    label, conf = clf.classes[top], float(probs[top])
    now = time.monotonic()
    state = lock.state
    lock.step(now, label, conf, hw.button())
    hw.refresh(now)
    if lock.state != state:
        print(f"[lock] {state} -> {lock.state}: {lock.status(now)}", flush=True)

    if perf["first_pred"] is None:
        perf["first_pred"] = now - T_START
        print(f"[lock] ready: first prediction {perf['first_pred']:.1f} s after start", flush=True)
    perf["frames"] += 1
    perf["grab_ms"].append(1000 * (t1 - t0))
    perf["infer_ms"].append(1000 * (t2 - t1))
    perf["last"] = (label, conf)
    if now - perf["since"] >= PERF_EVERY_S:
        rec = {"fps": round(perf["frames"] / (now - perf["since"]), 2),
               "grab_ms_median": round(float(np.median(perf["grab_ms"])), 2),
               "preprocess_infer_ms_median": round(float(np.median(perf["infer_ms"])), 2),
               "preprocess_infer_ms_p95": round(float(np.percentile(perf["infer_ms"], 95)), 2),
               "backend": clf.net.name, "startup_s": round(perf["first_pred"], 2), "state": lock.state}
        append(DATA / "perf.jsonl", rec)
        print(f"[perf] {rec['fps']} fps, grab {rec['grab_ms_median']} ms, preprocess+network "
              f"{rec['preprocess_infer_ms_median']} ms; seeing {label} {conf:.0%}; {lock.status(now)}", flush=True)
        perf.update(frames=0, grab_ms=[], infer_ms=[], since=now)


App.run(user_loop=loop)
