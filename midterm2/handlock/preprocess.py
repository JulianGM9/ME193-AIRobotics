"""The one preprocessing pipeline, shared by capture, training, the live demo and the UNO Q (DECISIONS.md D4, D15, D23).

numpy + cv2 only (no torch), so this exact file can be copied to the board.

  frame (BGR, 1280x720) -> crop_roi -> to_stored: grayscale at the stored size, what data/raw/ holds
                                     -> to_input: float32 at the input size, per-image normalized

The ROI [x, y, w, h] always has the rig's aspect ratio, so every crop resizes without distortion.
Input sizes are multiples of 8, so the network's three 2x2 poolings halve them cleanly.
"""
import cv2
import numpy as np

ASPECTS = {  # name: (ratio w, ratio h, stored (w, h), network input (w, h))
    "4:3": (4, 3, (160, 120), (128, 96)),
    "1:1": (1, 1, (128, 128), (96, 96)),
    "16:9": (16, 9, (192, 108), (128, 72)),
}
MIN_ROI_W = 160
# A stored image flatter than this (pixel std) is an empty view, whatever the network says (D39): per-image
# normalization would stretch faint paper wrinkles into strong shapes. Training "none" images are >= 9.9, hands >= 20.8.
BLANK_STD = 12.0


def stored_size(aspect):
    return ASPECTS[aspect][2]


def input_size(aspect):
    return ASPECTS[aspect][3]


def aspect_of_stored(img):
    """The aspect name for a stored image, from its shape."""
    h, w = img.shape[:2]
    return next(a for a, (_, _, size, _) in ASPECTS.items() if size == (w, h))


def roi_height(w, aspect):
    rw, rh = ASPECTS[aspect][:2]
    return round(w * rh / rw)


def clamp_roi(roi, frame_w, frame_h, aspect):
    """Keep the box [x, y, w, h] inside the frame; h is always recomputed from w and the aspect."""
    rw, rh = ASPECTS[aspect][:2]
    x, y, w = (int(v) for v in roi[:3])
    w = max(MIN_ROI_W, min(w, frame_w, frame_h * rw // rh))
    h = roi_height(w, aspect)
    return [max(0, min(x, frame_w - w)), max(0, min(y, frame_h - h)), w, h]


def crop_roi(frame, roi):
    x, y, w, h = roi
    return frame[y:y + h, x:x + w]


def to_stored(crop, size_wh):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    # INTER_AREA averages the pixels it merges when shrinking, instead of skipping some, so thin
    # features like the gaps between fingers don't flicker or alias away.
    return cv2.resize(gray, size_wh, interpolation=cv2.INTER_AREA)


_CLAHE = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4))


def to_input(stored, size_wh, clahe=False):
    """Stored uint8 image -> float32 at the input size, mean 0 and std 1 for this image alone (D17, D20).

    clahe=True first evens out contrast tile by tile (4x4 tiles), so shadowed and brightly lit
    regions look alike (D25).
    """
    if clahe:
        stored = _CLAHE.apply(stored)
    small = cv2.resize(stored, size_wh, interpolation=cv2.INTER_AREA).astype(np.float32)
    return (small - small.mean()) / (small.std() + 1e-6)


def is_blank(stored):
    """True for a near-uniform view (no hand): skip the network and call it "none" (D39)."""
    return float(stored.std()) < BLANK_STD


def blank_probs(classes):
    return np.array([1.0 if c == "none" else 0.0 for c in classes], dtype=np.float32)
