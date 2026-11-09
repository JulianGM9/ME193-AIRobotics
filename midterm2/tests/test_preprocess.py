import numpy as np

from handlock.preprocess import aspect_of_stored, clamp_roi, crop_roi, input_size, stored_size, to_stored


def test_clamp_roi_keeps_box_inside_frame_with_its_aspect():
    assert clamp_roi([1200, 700, 640], 1280, 720, "16:9") == [640, 360, 640, 360]
    assert clamp_roi([-5, -5, 5000], 1280, 720, "16:9") == [0, 0, 1280, 720]
    assert clamp_roi([-5, -5, 5000], 1280, 720, "4:3") == [0, 0, 960, 720]
    assert clamp_roi([900, 0, 800], 1280, 720, "1:1") == [560, 0, 720, 720]
    assert clamp_roi([0, 0, 10], 1280, 720, "4:3") == [0, 0, 160, 120]


def test_input_sizes_halve_cleanly_three_times():
    for aspect in ("4:3", "1:1", "16:9"):
        w, h = input_size(aspect)
        assert w % 8 == 0 and h % 8 == 0


def test_stored_image_size_and_aspect_round_trip():
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[100:400, 400:700] = 255
    stored = to_stored(crop_roi(frame, [160, 0, 960, 720]), stored_size("4:3"))
    assert stored.shape == (120, 160) and stored.dtype == np.uint8
    assert stored.max() == 255 and stored.min() == 0
    assert aspect_of_stored(stored) == "4:3"
