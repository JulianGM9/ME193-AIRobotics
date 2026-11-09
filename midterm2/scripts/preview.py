"""Live preview of the external webcam with the region-of-interest (ROI) box (Phase 1).

Run from midterm2/:
  ../.venv/bin/python scripts/preview.py

Keys (click the window first):
  w a s d   move the ROI 10 px      W A S D   move 1 px
  [ ]       shrink / grow the ROI (stays 16:9)   c   center it
  Enter     save camera name + ROI to configs/camera.json
  q / Esc   quit

Top-left inset: the ROI exactly as it will be stored in the dataset (192x108 grayscale), shown 2x.
"""
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from handlock.camera import CAPTURE_H, CAPTURE_W, find_external, load_rig, open_capture, save_rig
from handlock.preprocess import STORED_H, STORED_W, clamp_roi, crop_roi, roi_height, to_stored

MOVES = {"w": (0, -10), "s": (0, 10), "a": (-10, 0), "d": (10, 0),
         "W": (0, -1), "S": (0, 1), "A": (-1, 0), "D": (1, 0)}


def main():
    rig = load_rig()
    cam = find_external(rig["name"])
    print(f"Using [{cam.index}] {cam.name}")
    cap = open_capture(cam)
    roi, saved_msg_until = rig["roi"], 0.0
    t_prev, fps = time.monotonic(), 0.0

    while True:
        ok, frame = cap.read()
        if not ok:
            print("Frame grab failed - was the webcam unplugged?")
            break
        now = time.monotonic()
        fps = 0.9 * fps + 0.1 / max(now - t_prev, 1e-6)
        t_prev = now

        stored = to_stored(crop_roi(frame, roi))
        clipped = np.mean(stored >= 250)  # fraction of blown-out (pure white) pixels

        view = frame.copy()
        x, y, w, h = roi
        cv2.rectangle(view, (x, y), (x + w, y + h), (0, 255, 0), 2)
        inset = cv2.resize(stored, (2 * STORED_W, 2 * STORED_H), interpolation=cv2.INTER_NEAREST)
        view[10:10 + 2 * STORED_H, 10:10 + 2 * STORED_W] = cv2.cvtColor(inset, cv2.COLOR_GRAY2BGR)
        lines = [f"{cam.name}  {CAPTURE_W}x{CAPTURE_H}  {fps:4.1f} fps",
                 f"ROI x={x} y={y} {w}x{h}   mean brightness {stored.mean():5.1f}",
                 f"blown-out pixels {clipped:5.1%}" + ("  <- too bright, lower the light" if clipped > 0.2 else "")]
        if now < saved_msg_until:
            lines.append("saved to configs/camera.json")
        for i, text in enumerate(lines):
            cv2.putText(view, text, (2 * STORED_W + 30, 30 + 28 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
        cv2.imshow("preview (external webcam)", view)

        key = cv2.waitKey(1) & 0xFF
        ch = chr(key) if key < 128 else ""
        if key in (ord("q"), 27):
            break
        if ch in MOVES:
            dx, dy = MOVES[ch]
            roi = clamp_roi([x + dx, y + dy, w], CAPTURE_W, CAPTURE_H)
        elif ch and ch in "[]":
            new_w = w + (-16 if ch == "[" else 16)  # 16 wide = 9 tall, so the box stays exactly 16:9
            new_h = roi_height(new_w)
            roi = clamp_roi([x + (w - new_w) // 2, y + (h - new_h) // 2, new_w], CAPTURE_W, CAPTURE_H)
        elif ch == "c":
            roi = clamp_roi([(CAPTURE_W - w) // 2, (CAPTURE_H - h) // 2, w], CAPTURE_W, CAPTURE_H)
        elif key == 13:
            save_rig(cam.name, roi)
            saved_msg_until = now + 2.0
            print(f"Saved name={cam.name!r} roi={roi}")

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
