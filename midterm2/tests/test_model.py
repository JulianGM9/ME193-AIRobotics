import numpy as np
import torch

from handlock.dataset import augment
from handlock.model import FingerCNN, layer_table
from handlock.preprocess import to_input
from handlock.train import confusion

AUG = {"rotate_deg": 20, "shift": 0.1, "scale": 0.1, "flip": 0.5, "gamma": [0.7, 1.4], "blur_p": 0.2, "noise": 3.0, "illum_p": 1.0, "illum": 0.4}


def test_shapes_and_parameter_count():
    rows = {name: (shape, n) for name, shape, n in layer_table(FingerCNN((128, 96)))}  # 4:3
    assert rows["pool3"][0] == (64, 12, 16)
    assert rows["flatten"][0] == (12288,)
    assert rows["fc"] == ((7,), 86_023)
    assert sum(n for _, n in rows.values()) == 109_575
    assert FingerCNN((128, 96))(torch.zeros(5, 1, 96, 128)).shape == (5, 7)
    # only fc depends on the image size: 16:9 and 1:1 both flatten to 9216 values
    for wh in ((128, 72), (96, 96)):
        assert sum(n for *_, n in layer_table(FingerCNN(wh))) == 88_071


def test_to_input_is_normalized_per_image():
    img = np.random.default_rng(0).integers(100, 200, (108, 192)).astype(np.uint8)
    x = to_input(img, (128, 96))
    assert x.shape == (96, 128) and x.dtype == np.float32
    assert abs(x.mean()) < 1e-4 and abs(x.std() - 1) < 1e-3
    # brightness and contrast (a*x + b) are cancelled, up to uint8 rounding - the reason augmentation uses gamma
    np.testing.assert_allclose(to_input((img * 0.8 + 30).astype(np.uint8), (128, 96)), x, atol=0.1)


def test_augment_keeps_shape_and_type():
    img = np.full((108, 192), 150, np.uint8)
    out = augment(img, np.random.default_rng(0), AUG)
    assert out.shape == img.shape and out.dtype == np.uint8


def test_confusion():
    cm = confusion(np.array([0, 1, 1, 2]), np.array([0, 1, 2, 2]), 3)
    assert cm.tolist() == [[1, 0, 0], [0, 1, 1], [0, 0, 1]]
