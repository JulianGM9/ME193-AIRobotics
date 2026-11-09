"""The one preprocessing pipeline, shared by capture, training, the live demo and the UNO Q (DECISIONS.md D4, D15).

numpy + cv2 only (no torch), so this exact file can be copied to the board.

  frame (BGR, 1280x720) -> crop_roi -> to_stored: 192x108 grayscale, what data/raw/ holds
                                     -> to_input: 128x72 float32, per-image normalized

The ROI is [x, y, w, h], always 16:9 like the camera frame, so every crop resizes without distortion.
"""
import cv2
import numpy as np

STORED_W, STORED_H = 192, 108
INPUT_W, INPUT_H = 128, 72
MIN_ROI_W = 160


def roi_height(w):
    return round(w * 9 / 16)


def clamp_roi(roi, frame_w, frame_h):
    """Keep the 16:9 box [x, y, w, h] inside the frame; h is always recomputed from w."""
    x, y, w = (int(v) for v in roi[:3])
    w = max(MIN_ROI_W, min(w, frame_w, frame_h * 16 // 9))
    h = roi_height(w)
    return [max(0, min(x, frame_w - w)), max(0, min(y, frame_h - h)), w, h]


def crop_roi(frame, roi):
    x, y, w, h = roi
    return frame[y:y + h, x:x + w]


def to_stored(crop):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    # INTER_AREA averages the pixels it merges when shrinking, instead of skipping some, so thin
    # features like the gaps between fingers don't flicker or alias away.
    return cv2.resize(gray, (STORED_W, STORED_H), interpolation=cv2.INTER_AREA)


def to_input(stored):
    """192x108 uint8 -> 72x128 float32 with mean 0 and std 1 for this image alone (DECISIONS.md D17, D20)."""
    small = cv2.resize(stored, (INPUT_W, INPUT_H), interpolation=cv2.INTER_AREA).astype(np.float32)
    return (small - small.mean()) / (small.std() + 1e-6)
