import numpy as np

from handlock.preprocess import STORED_H, STORED_W, clamp_roi, crop_roi, to_stored


def test_clamp_roi_keeps_16_9_box_inside_frame():
    assert clamp_roi([1200, 700, 640], 1280, 720) == [640, 360, 640, 360]
    assert clamp_roi([-5, -5, 5000], 1280, 720) == [0, 0, 1280, 720]
    assert clamp_roi([0, 0, 10], 1280, 720) == [0, 0, 160, 90]


def test_stored_image_is_192x108_gray():
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[100:400, 400:700] = 255
    stored = to_stored(crop_roi(frame, [80, 45, 1120, 630]))
    assert stored.shape == (STORED_H, STORED_W) and stored.dtype == np.uint8
    assert stored.max() == 255 and stored.min() == 0
