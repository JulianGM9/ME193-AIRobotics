"""Mac vs UNO Q benchmark: the same code, model and S06 images on both (Phase 6, DECISIONS.md D34).

  Mac:    ../.venv/bin/python scripts/benchmark.py
  board:  deployed as python/benchmark.py by scripts/deploy_board.sh, run inside the app's container
          (the deploy script prints the command)

Torch-free (handlock/portable.py), so it runs on the board. For each backend (onnxruntime, NumPy) it measures
  load       seconds to load the model
  parity     largest logit difference from the Mac's PyTorch (models/parity_s06.npz), and accuracy on S06
  latency    per single image, as in the live loop: preprocessing (to_input) and the network, median and p95
and the process's peak memory. Writes reports/benchmark_<machine>.json (data/ on the board).
"""
import time

T0 = time.perf_counter()

import json
import platform
import resource
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE if (HERE / "models").exists() else HERE.parent  # board: python/ ; Mac: midterm2/
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

from handlock.portable import NumpyNet, OnnxNet
from handlock.preprocess import to_input

T_IMPORT = time.perf_counter() - T0
LATENCY_IMAGES = 200


def main():
    machine = "unoq" if platform.machine() == "aarch64" and platform.system() == "Linux" else "mac"
    prep = json.loads((ROOT / "models" / "preprocess.json").read_text())
    ref = np.load(ROOT / "models" / "parity_s06.npz")
    stored = [cv2.imread(str(ROOT / f), cv2.IMREAD_GRAYSCALE) for f in ref["files"]]
    missing = sum(im is None for im in stored)
    if missing:
        raise SystemExit(f"{missing} S06 images missing under {ROOT / 'data'}")
    input_wh, clahe = tuple(prep["input_size_wh"]), prep.get("clahe", False)
    x = np.stack([to_input(im, input_wh, clahe) for im in stored])[:, None]  # (N, 1, H, W)

    out = {"machine": machine, "platform": platform.platform(), "python": platform.python_version(),
           "numpy": np.__version__, "opencv": cv2.__version__, "cpus": __import__("os").cpu_count(),
           "import_s": round(T_IMPORT, 3), "images": len(x), "backends": {}}
    print(f"{machine}: {out['platform']}, Python {out['python']}, numpy {out['numpy']}, OpenCV {out['opencv']}")
    print(f"imports {T_IMPORT:.2f} s")

    for make in (lambda: OnnxNet(ROOT / "models" / "model.onnx"), lambda: NumpyNet(ROOT / "models" / "model.npz")):
        t = time.perf_counter()
        try:
            net = make()
        except ImportError as e:
            print(f"  skipped: {e}")
            continue
        load_s = time.perf_counter() - t
        logits = np.concatenate([net(x[i:i + 64]) for i in range(0, len(x), 64)])
        acc = float((logits.argmax(1) == ref["labels"]).mean())
        diff = float(np.abs(logits - ref["logits"]).max())
        same = float((logits.argmax(1) == ref["logits"].argmax(1)).mean())

        pre_ms, net_ms = [], []
        for im in stored[:LATENCY_IMAGES]:
            t = time.perf_counter()
            xi = to_input(im, input_wh, clahe)[None, None]
            t1 = time.perf_counter()
            net(xi)
            pre_ms.append(1000 * (t1 - t))
            net_ms.append(1000 * (time.perf_counter() - t1))
        pre_ms, net_ms = pre_ms[10:], net_ms[10:]  # the first runs include one-time warm-up
        r = {"load_s": round(load_s, 3), "max_logit_diff_vs_pytorch": diff, "same_prediction": same,
             "accuracy_s06": acc, "preprocess_ms_median": round(float(np.median(pre_ms)), 3),
             "network_ms_median": round(float(np.median(net_ms)), 3),
             "network_ms_p95": round(float(np.percentile(net_ms, 95)), 3)}
        out["backends"][net.name] = r
        print(f"  {net.name:12s} load {load_s:.2f} s | S06 accuracy {acc:.1%}, max logit diff {diff:.1e}, "
              f"same prediction {same:.1%} | per image: preprocess {r['preprocess_ms_median']:.2f} ms, "
              f"network {r['network_ms_median']:.2f} ms (p95 {r['network_ms_p95']:.2f})")

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    out["peak_memory_mb"] = round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)  # bytes vs KB
    print(f"peak memory {out['peak_memory_mb']} MB")
    dest = (ROOT / ("reports" if machine == "mac" else "data") / f"benchmark_{machine}.json")
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(json.dumps(out, indent=2) + "\n")
    print(f"wrote {dest}")


if __name__ == "__main__":
    main()
