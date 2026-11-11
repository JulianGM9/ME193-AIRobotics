"""Export the trained model for the UNO Q and check the copies compute the same thing (Phase 6, D32).

Run from midterm2/:
  ../.venv/bin/python scripts/export_onnx.py

Writes
  models/model.onnx            the network as an ONNX graph, for onnxruntime on the board
  models/model.npz             the raw weights, for the NumPy fallback (handlock/portable.py)
  models/parity_s06.npz        PyTorch's logits for every S06 image, so the board can check its own against them
and compares PyTorch, onnxruntime and NumPy logits on all of S06 (the network input, after preprocessing).
"""
import sys
import time
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from handlock.config import load_config
from handlock.dataset import HandDataset
from handlock.infer import load_model
from handlock.portable import NumpyNet, OnnxNet

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"


def main():
    model, classes, prep = load_model()
    w, h = prep["input_size_wh"]
    torch.onnx.export(model, torch.zeros(1, 1, h, w), MODELS / "model.onnx", input_names=["image"],
                      output_names=["logits"], dynamic_axes={"image": {0: "batch"}, "logits": {0: "batch"}},
                      opset_version=17, dynamo=False)
    np.savez(MODELS / "model.npz", **{k: v.numpy() for k, v in model.state_dict().items()})
    for f in ("model.onnx", "model.npz"):
        print(f"wrote models/{f}: {(MODELS / f).stat().st_size / 1024:.0f} KB")

    test = load_config()["split"]["test"]
    ds = HandDataset(test, clahe=prep.get("clahe", False))
    x = torch.stack([ds[i][0] for i in range(len(ds))])  # (N, 1, H, W), preprocessed exactly as in training
    with torch.no_grad():
        ref = model(x).numpy()
    files = [str(p.relative_to(ROOT)) for p in ds.paths]
    np.savez(MODELS / "parity_s06.npz", files=np.array(files), labels=ds.labels, logits=ref)

    print(f"\nparity on {len(x)} {test} images (largest difference in any logit vs PyTorch):")
    for net in (OnnxNet(MODELS / "model.onnx"), NumpyNet(MODELS / "model.npz")):
        t0 = time.perf_counter()
        out = net(x.numpy())
        ms = 1000 * (time.perf_counter() - t0) / len(x)
        same = (out.argmax(1) == ref.argmax(1)).mean()
        print(f"  {net.name:12s} max |diff| {np.abs(out - ref).max():.2e}   same prediction {same:.1%}   "
              f"{ms:.2f} ms/image (batched)")
    print(f"  accuracy {(ref.argmax(1) == ds.labels).mean():.1%} (PyTorch)")


if __name__ == "__main__":
    main()
