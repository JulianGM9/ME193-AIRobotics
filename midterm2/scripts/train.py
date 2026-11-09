"""Train FingerCNN on the training sessions, evaluate on the validation session (Phase 3).

Run from midterm2/:
  ../.venv/bin/python scripts/train.py
  ../.venv/bin/python scripts/train.py train.epochs=40 model.dropout=0.5   # config overrides
  ../.venv/bin/python scripts/train.py --final    # train on train + val sessions, fixed epochs (D26)

The locked test session (S06) is never read here.
Writes models/model.pt, models/preprocess.json, reports/train_metrics.json and reports/figures/*.png.
"""
import json
import sys
import time
from pathlib import Path

import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from handlock import plots
from handlock.camera import load_rig
from handlock.config import load_config
from handlock.data import CLASSES
from handlock.dataset import HandDataset
from handlock.model import layer_table
from handlock.preprocess import input_size, stored_size
from handlock.train import confusion, pick_device, predict, train

ROOT = Path(__file__).resolve().parents[1]
MODELS, REPORTS, FIGS = ROOT / "models", ROOT / "reports", ROOT / "reports" / "figures"


def print_layer_table(model):
    total = 0
    print(f"{'layer':<12} {'output shape':<16} {'params':>8}")
    for name, shape, n in layer_table(model):
        total += n
        print(f"{name:<12} {'x'.join(map(str, shape)):<16} {n:>8,}")
    print(f"{'total':<12} {'':<16} {total:>8,}")


def main():
    final = "--final" in sys.argv
    cfg = load_config([a for a in sys.argv[1:] if a != "--final"])
    if final:
        cfg["split"]["train"], cfg["split"]["val"] = cfg["split"]["train"] + cfg["split"]["val"], []
        cfg["train"]["epochs"] = cfg["train"]["final_epochs"]
    assert not set(cfg["split"]["test"]) & set(cfg["split"]["train"] + cfg["split"]["val"]), "test session leaked"
    for d in (MODELS, FIGS):
        d.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    model, history, best = train(cfg)
    train_s = time.time() - t0
    print_layer_table(model)

    # with --final there is no validation session: report on the (unaugmented) training data instead
    val = HandDataset(cfg["split"]["val"] or cfg["split"]["train"], clahe=cfg["preprocess"]["clahe"])
    label = "validation" if cfg["split"]["val"] else "training data (not a generalization estimate)"
    y, pred, probs = predict(model, val, "cpu")
    cm = confusion(y, pred, len(CLASSES))
    acc = {c: float(cm[k, k] / max(cm[k].sum(), 1)) for k, c in enumerate(CLASSES)}
    val_acc = float((y == pred).mean())
    print(f"\nkept epoch {best}: {label} accuracy {val_acc:.1%}  ({train_s:.0f} s on {pick_device(cfg['train']['device'])})")
    print("per class: " + "  ".join(f"{c} {a:.0%}" for c, a in acc.items()))
    print("confusion (rows = true, columns = predicted):\n" + "\n".join(
        f"{c:>5} " + " ".join(f"{v:4d}" for v in row) for c, row in zip(CLASSES, cm)))

    torch.save({"state_dict": model.state_dict(), "classes": CLASSES, "config": cfg, "best_epoch": best,
                "input_wh": model.input_wh, "final": final}, MODELS / "model.pt")
    rig = load_rig()
    if rig["aspect"] != val.aspect:
        print(f"WARNING: configs/camera.json is {rig['aspect']} but the data is {val.aspect}")
    (MODELS / "preprocess.json").write_text(json.dumps({
        "classes": CLASSES, "camera_name": rig["name"], "capture_size": [1280, 720],
        "aspect": val.aspect, "roi_xywh": rig["roi"],
        "stored_size_wh": list(stored_size(val.aspect)), "input_size_wh": list(input_size(val.aspect)),
        "grayscale": "cv2.COLOR_BGR2GRAY", "resize": "cv2.INTER_AREA",
        "clahe": cfg["preprocess"]["clahe"], "clahe_params": {"clipLimit": 2.0, "tileGridSize": [4, 4]},
        "normalize": "per image: (x - mean) / (std + 1e-6)"}, indent=2) + "\n")
    (REPORTS / "train_metrics.json").write_text(json.dumps({
        "config": cfg, "final": final, "best_epoch": best, "train_seconds": round(train_s, 1),
        "evaluated_on": label, "accuracy": val_acc, "per_class": acc, "confusion": cm.tolist(),
        "history": history}, indent=2) + "\n")

    plots.curves(history, best, FIGS / "curves.png")
    plots.augmentation_grid(val.images, val.labels, CLASSES, cfg["augment"], FIGS / "augmentation_grid.png")
    if not final:
        plots.confusion_matrix(cm, CLASSES, FIGS / "confusion_val.png", f"Validation {cfg['split']['val']}: {val_acc:.1%}")
        plots.per_class(acc, FIGS / "per_class_val.png", "Validation accuracy per class")
        plots.mistakes(val.images, y, pred, probs, CLASSES, FIGS / "mistakes_val.png")
    print(f"saved {MODELS / 'model.pt'} and figures in {FIGS}")


if __name__ == "__main__":
    main()
