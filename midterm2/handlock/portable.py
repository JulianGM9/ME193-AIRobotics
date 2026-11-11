"""Torch-free inference for the UNO Q (DECISIONS.md D10, D32): onnxruntime, or the same network in plain NumPy.

numpy + cv2 only (onnxruntime if installed), so this file is copied to the board with preprocess.py.

  OnnxNet(models/model.onnx)   the exported graph, run by onnxruntime
  NumpyNet(models/model.npz)   the same arithmetic written out by hand: the fallback if onnxruntime won't
                               install, and a readable statement of what the network computes
  Classifier(model_dir, roi)   frame -> probabilities, with the saved preprocessing (models/preprocess.json)
"""
import json
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from handlock.preprocess import blank_probs, crop_roi, is_blank, to_input, to_stored


class OnnxNet:
    name = "onnxruntime"

    def __init__(self, path, threads=None):
        import onnxruntime as ort
        opts = ort.SessionOptions()
        if threads:
            opts.intra_op_num_threads = threads
        self.session = ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name

    def __call__(self, x):
        """x float32 (N, 1, H, W) -> logits (N, 7)"""
        return self.session.run(None, {self.input: np.ascontiguousarray(x, np.float32)})[0]


def conv2d(x, w, b, pad):
    """x (N, C, H, W), w (O, C, k, k) -> (N, O, H, W), stride 1, zero padding `pad`.

    Every output pixel is a dot product between one k x k x C patch of the input and each filter: here all
    patches are laid out as rows of a matrix (N*H*W, C*k*k), so the whole layer is one matrix multiply.
    """
    n, c, h, wd = x.shape
    o, _, k, _ = w.shape
    x = np.pad(x, ((0, 0), (0, 0), (pad, pad), (pad, pad)))
    patches = sliding_window_view(x, (k, k), axis=(2, 3))  # (N, C, H, W, k, k), a view: no copy yet
    patches = patches.transpose(0, 2, 3, 1, 4, 5).reshape(n * h * wd, c * k * k)
    out = patches @ w.reshape(o, -1).T + b  # (N*H*W, O)
    return out.reshape(n, h, wd, o).transpose(0, 3, 1, 2)


def maxpool2(x):
    n, c, h, w = x.shape
    return x.reshape(n, c, h // 2, 2, w // 2, 2).max(axis=(3, 5))


class NumpyNet:
    name = "numpy"

    def __init__(self, path):
        p = np.load(path)
        self.layers = [(p[f"conv{i}.weight"], p[f"conv{i}.bias"]) for i in (1, 2, 3)]
        self.fc_w, self.fc_b = p["fc.weight"], p["fc.bias"]

    def __call__(self, x):
        x = np.asarray(x, np.float32)
        for w, b in self.layers:
            x = maxpool2(np.maximum(conv2d(x, w, b, pad=w.shape[-1] // 2), 0))  # conv -> ReLU -> pool
        return x.reshape(len(x), -1) @ self.fc_w.T + self.fc_b  # flatten -> fc (dropout is off at inference)


def softmax(logits):
    e = np.exp(logits - logits.max(axis=-1, keepdims=True))
    return e / e.sum(axis=-1, keepdims=True)


def load_net(model_dir, backend="auto"):
    """backend: "onnx", "numpy", or "auto" (onnxruntime if it imports, else NumPy)."""
    model_dir = Path(model_dir)
    if backend in ("onnx", "auto"):
        try:
            return OnnxNet(model_dir / "model.onnx")
        except ImportError:
            if backend == "onnx":
                raise
    return NumpyNet(model_dir / "model.npz")


class Classifier:
    """classifier(frame) -> (probabilities over classes, stored image, network input). Same as infer.Classifier."""

    def __init__(self, model_dir, roi, backend="auto"):
        self.prep = json.loads((Path(model_dir) / "preprocess.json").read_text())
        self.classes = self.prep["classes"]
        self.net = load_net(model_dir, backend)
        self.roi = roi
        self.stored_wh = tuple(self.prep["stored_size_wh"])
        self.input_wh = tuple(self.prep["input_size_wh"])

    def __call__(self, frame):
        stored = to_stored(crop_roi(frame, self.roi), self.stored_wh)
        x = to_input(stored, self.input_wh, self.prep.get("clahe", False))
        if is_blank(stored):
            return blank_probs(self.classes), stored, x
        return softmax(self.net(x[None, None])[0]), stored, x
