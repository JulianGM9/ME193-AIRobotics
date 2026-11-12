"""What each layer of the trained network "sees", for the video (Phase 8). Writes reports/figures/:

  filters_conv1.png         the 16 learned 5x5 kernels of the first layer
  feature_maps_<digit>.png  one real training image, then 8 channels after each conv+ReLU and pooling, then the
                            7 class probabilities

Run from midterm2/:  ../.venv/bin/python scripts/feature_maps.py [digit ...]   (default: 0 3 5)
"""
import sys
from pathlib import Path

import cv2
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import torch
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from handlock.infer import load_model
from handlock.preprocess import to_input

FIG = ROOT / "reports" / "figures"
SHOW = 8  # channels shown per layer
LAYERS = ["conv1+relu", "pool1", "conv2+relu", "pool2", "conv3+relu", "pool3"]


def filters(model):
    w = model.conv1.weight.detach()[:, 0]  # (16, 5, 5)
    fig, axes = plt.subplots(2, 8, figsize=(10, 3.8))
    for i, a in enumerate(axes.flat):
        a.imshow(w[i], cmap="RdBu_r", vmin=-w.abs().max(), vmax=w.abs().max())
        a.set_title(f"filter {i + 1}", fontsize=8)
        a.axis("off")
    fig.suptitle("conv1: 16 learned 5x5 kernels (red = +weight, blue = -weight)")
    fig.tight_layout()
    fig.savefig(FIG / "filters_conv1.png", dpi=130)
    plt.close(fig)


def feature_maps(model, classes, prep, digit):
    path = sorted((ROOT / "data" / "raw" / "S07" / digit).glob("*.png"))[10]
    x = torch.from_numpy(to_input(cv2.imread(str(path), cv2.IMREAD_GRAYSCALE), tuple(prep["input_size_wh"])))
    trace = []
    with torch.no_grad():
        probs = F.softmax(model(x[None, None], trace), dim=1)[0]
    outs = dict(trace)
    fig, axes = plt.subplots(len(LAYERS) + 1, SHOW, figsize=(SHOW * 1.6, (len(LAYERS) + 1) * 1.45))
    for a in axes.flat:
        a.axis("off")
    axes[0, 0].imshow(x, cmap="gray")
    axes[0, 0].set_title(f"input 1x{x.shape[0]}x{x.shape[1]}", fontsize=8)
    bar = fig.add_subplot(len(LAYERS) + 1, 2, 2)
    bar.bar(classes, probs.numpy(), color=["#888"] * len(classes))
    bar.set_ylim(0, 1)
    bar.set_title(f"softmax: {classes[int(probs.argmax())]} ({probs.max():.0%})", fontsize=9)
    for r, name in enumerate(LAYERS, start=1):
        t = outs[name][0]
        for c in range(SHOW):
            axes[r, c].imshow(t[c], cmap="magma")
        axes[r, 0].set_title(f"{name}  {'x'.join(map(str, t.shape))}", fontsize=8, loc="left")
    fig.suptitle(f'One "{digit}" through the network: 8 of each layer\'s channels (bright = strong response)')
    fig.tight_layout()
    fig.savefig(FIG / f"feature_maps_{digit}.png", dpi=130)
    plt.close(fig)


def main():
    model, classes, prep = load_model()
    filters(model)
    for d in sys.argv[1:] or ["0", "3", "5"]:
        feature_maps(model, classes, prep, d)
    print(f"Wrote {FIG}/filters_conv1.png and feature_maps_*.png")


if __name__ == "__main__":
    main()
