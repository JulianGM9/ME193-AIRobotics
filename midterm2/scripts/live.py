"""Live finger-count recognition from the external webcam (Phase 4).

Run from midterm2/:
  ../.venv/bin/python scripts/live.py

Keys (click the window first):  s  save a snapshot to reports/live_snapshots/    q / Esc  quit

Inference runs on the CPU: for one small image at a time, copying it to the M1 GPU costs more than it saves.
"""
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn.functional as F

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from handlock.camera import find_external, load_rig, open_capture
from handlock.model import FingerCNN
from handlock.preprocess import crop_roi, to_input, to_stored

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOTS = ROOT / "reports" / "live_snapshots"
CONFIDENT = 0.85  # the planned lock threshold (PLAN.md, lock state machine)
GREEN, ORANGE, WHITE, GRAY = (0, 200, 0), (0, 165, 255), (255, 255, 255), (90, 90, 90)


def load_model():
    ck = torch.load(ROOT / "models" / "model.pt", weights_only=False)
    model = FingerCNN(ck["input_wh"], dropout=ck["config"]["model"]["dropout"])
    model.load_state_dict(ck["state_dict"])
    model.eval()
    prep = json.loads((ROOT / "models" / "preprocess.json").read_text())
    return model, ck["classes"], prep


def draw_bars(view, probs, classes, top):
    x0, y0, bar_w = view.shape[1] - 330, 20, 220
    cv2.rectangle(view, (x0 - 10, y0 - 10), (view.shape[1] - 10, y0 + 34 * len(classes) + 5), (30, 30, 30), -1)
    for i, (c, p) in enumerate(zip(classes, probs)):
        y = y0 + 34 * i
        color = (GREEN if p >= CONFIDENT else ORANGE) if i == top else GRAY
        cv2.putText(view, f"{c:>4}", (x0, y + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, WHITE, 2)
        cv2.rectangle(view, (x0 + 60, y + 5), (x0 + 60 + int(bar_w * p), y + 27), color, -1)
        cv2.putText(view, f"{p:4.0%}", (x0 + 60 + bar_w - 55, y + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, WHITE, 1)


def main():
    model, classes, prep = load_model()
    rig = load_rig()
    if [rig["name"], rig["aspect"], rig["roi"]] != [prep["camera_name"], prep["aspect"], prep["roi_xywh"]]:
        print(f"WARNING: the rig changed since training (now {rig['name']} {rig['aspect']} {rig['roi']}, trained with "
              f"{prep['camera_name']} {prep['aspect']} {prep['roi_xywh']}). Expect worse predictions until retraining.")
    if rig["aspect"] != prep["aspect"]:
        raise SystemExit("The box shape differs from the model's; retrain, or set the shape back in preview.py.")
    stored_wh, input_wh = tuple(prep["stored_size_wh"]), tuple(prep["input_size_wh"])
    in_w, in_h = input_wh
    cam = find_external(rig["name"])
    cap = open_capture(cam)
    SNAPSHOTS.mkdir(parents=True, exist_ok=True)

    prev, held, fps, t_prev, infer_ms = None, 0, 0.0, time.monotonic(), []
    while True:
        ok, frame = cap.read()
        if not ok:
            print("Frame grab failed - was the webcam unplugged?")
            break
        stored = to_stored(crop_roi(frame, rig["roi"]), stored_wh)
        x = torch.from_numpy(to_input(stored, input_wh, prep.get("clahe", False)))[None, None]  # (1, 1, H, W)
        t0 = time.perf_counter()
        with torch.no_grad():
            probs = F.softmax(model(x), dim=1)[0].numpy()
        infer_ms.append(1000 * (time.perf_counter() - t0))
        top = int(probs.argmax())
        held = held + 1 if top == prev else 1
        prev = top
        now = time.monotonic()
        fps = 0.9 * fps + 0.1 / max(now - t_prev, 1e-6)
        t_prev = now

        view = frame.copy()
        rx, ry, rw, rh = rig["roi"]
        color = GREEN if probs[top] >= CONFIDENT else ORANGE
        cv2.rectangle(view, (rx, ry), (rx + rw - 1, ry + rh - 1), color, 4)
        net_in = cv2.normalize(x[0, 0].numpy(), None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
        view[10:10 + 2 * in_h, 10:10 + 2 * in_w] = cv2.cvtColor(
            cv2.resize(net_in, (2 * in_w, 2 * in_h), interpolation=cv2.INTER_NEAREST), cv2.COLOR_GRAY2BGR)
        cv2.putText(view, "network input", (14, 2 * in_h + 32), cv2.FONT_HERSHEY_SIMPLEX, 0.6, WHITE, 2)
        cv2.putText(view, f"{classes[top]}", (30, view.shape[0] - 60), cv2.FONT_HERSHEY_SIMPLEX, 4, color, 8)
        cv2.putText(view, f"{probs[top]:.0%}   held {held} frames", (30 + 60 * len(classes[top]) + 50, view.shape[0] - 70),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.1, color, 3)
        cv2.putText(view, f"{fps:4.1f} fps   inference {np.median(infer_ms[-30:]):.1f} ms (CPU)",
                    (30, view.shape[0] - 20), cv2.FONT_HERSHEY_SIMPLEX, 0.7, WHITE, 2)
        draw_bars(view, probs, classes, top)
        cv2.imshow("live finger count (external webcam)", view)

        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), 27):
            break
        if key == ord("s"):
            name = f"{time.strftime('%H%M%S')}_pred-{classes[top]}_{probs[top]:.0%}.png".replace("%", "pct")
            cv2.imwrite(str(SNAPSHOTS / name), stored)
            print(f"snapshot {name}: " + "  ".join(f"{c} {p:.0%}" for c, p in zip(classes, probs)))

    cap.release()
    cv2.destroyAllWindows()
    if infer_ms:
        ms = np.array(infer_ms[10:] or infer_ms)
        print(f"inference on CPU: median {np.median(ms):.2f} ms, 95th percentile {np.percentile(ms, 95):.2f} ms "
              f"over {len(ms)} frames")


if __name__ == "__main__":
    main()
