"""Live preview of the external webcam with the region-of-interest (ROI) box (Phase 1).

Run from midterm2/:
  ../.venv/bin/python scripts/preview.py

Keys (click the window first):
  w a s d   move the ROI 10 px      W A S D   move 1 px
  [ ]       shrink / grow the ROI   c         center it
  r         cycle the box shape: 4:3 -> 1:1 -> 16:9
  Enter     save camera name, shape and ROI to configs/camera.json
  q / Esc   quit

Top-left inset: the ROI exactly as it will be stored in the dataset (grayscale), shown 2x.
"""
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from handlock.camera import CAPTURE_H, CAPTURE_W, find_external, load_rig, open_capture, save_rig
from handlock.preprocess import ASPECTS, clamp_roi, crop_roi, roi_height, stored_size, to_stored

MOVES = {"w": (0, -10), "s": (0, 10), "a": (-10, 0), "d": (10, 0),
         "W": (0, -1), "S": (0, 1), "A": (-1, 0), "D": (1, 0)}


def main():
    rig = load_rig()
    cam = find_external(rig["name"])
    print(f"Using [{cam.index}] {cam.name}")
    cap = open_capture(cam)
    aspect, roi, saved_msg_until = rig["aspect"], rig["roi"], 0.0
    t_prev, fps = time.monotonic(), 0.0

    while True:
        ok, frame = cap.read()
        if not ok:
            print("Frame grab failed - was the webcam unplugged?")
            break
        now = time.monotonic()
        fps = 0.9 * fps + 0.1 / max(now - t_prev, 1e-6)
        t_prev = now

        sw, sh = stored_size(aspect)
        stored = to_stored(crop_roi(frame, roi), (sw, sh))
        clipped = np.mean(stored >= 250)  # fraction of blown-out (pure white) pixels

        view = frame.copy()
        x, y, w, h = roi
        cv2.rectangle(view, (x, y), (x + w - 1, y + h - 1), (0, 255, 0), 2)
        inset = cv2.resize(stored, (2 * sw, 2 * sh), interpolation=cv2.INTER_NEAREST)
        view[10:10 + 2 * sh, 10:10 + 2 * sw] = cv2.cvtColor(inset, cv2.COLOR_GRAY2BGR)
        lines = [f"{cam.name}  {CAPTURE_W}x{CAPTURE_H}  {fps:4.1f} fps",
                 f"shape {aspect} (r)  ROI x={x} y={y} {w}x{h}",
                 f"mean brightness {stored.mean():5.1f}",
                 f"blown-out pixels {clipped:5.1%}" + ("  <- too bright, lower the light" if clipped > 0.2 else "")]
        if now < saved_msg_until:
            lines.append("saved to configs/camera.json")
        for i, text in enumerate(lines):
            cv2.putText(view, text, (2 * sw + 30, 30 + 28 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
        cv2.imshow("preview (external webcam)", view)

        key = cv2.waitKey(1) & 0xFF
        ch = chr(key) if key < 128 else ""
        if key in (ord("q"), 27):
            break
        if ch in MOVES:
            dx, dy = MOVES[ch]
            roi = clamp_roi([x + dx, y + dy, w], CAPTURE_W, CAPTURE_H, aspect)
        elif ch and ch in "[]":
            new_w = w + (-16 if ch == "[" else 16)
            new_h = roi_height(new_w, aspect)
            roi = clamp_roi([x + (w - new_w) // 2, y + (h - new_h) // 2, new_w], CAPTURE_W, CAPTURE_H, aspect)
        elif ch == "c":
            roi = clamp_roi([(CAPTURE_W - w) // 2, (CAPTURE_H - h) // 2, w], CAPTURE_W, CAPTURE_H, aspect)
        elif ch == "r":
            names = list(ASPECTS)
            aspect = names[(names.index(aspect) + 1) % len(names)]
            new_h = roi_height(w, aspect)  # keep the width and the center, change the height
            roi = clamp_roi([x, y + (h - new_h) // 2, w], CAPTURE_W, CAPTURE_H, aspect)
        elif key == 13:
            save_rig(cam.name, aspect, roi)
            saved_msg_until = now + 2.0
            print(f"Saved name={cam.name!r} aspect={aspect} roi={roi}")

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
