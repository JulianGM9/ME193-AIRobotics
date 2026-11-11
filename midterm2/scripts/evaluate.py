"""The one-time final test on the locked session (DECISIONS.md D5, D26).

Run from midterm2/:
  ../.venv/bin/python scripts/evaluate.py --final

Scores models/model.pt on config.yaml's test sessions (S06), which no training run or setting choice has used.
Run it once, after the model is frozen: if the model changes because of this score, S06 stops being an honest test.
Writes reports/test_metrics.json and reports/figures/{confusion,per_class,mistakes}_test.png.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from handlock import plots
from handlock.config import load_config
from handlock.data import CLASSES
from handlock.dataset import HandDataset
from handlock.infer import load_model
from handlock.train import confusion, predict

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "test_metrics.json"
FIGS = ROOT / "reports" / "figures"


def main():
    if "--final" not in sys.argv:
        raise SystemExit("This scores the locked test set; it is meant to run once. Add --final to confirm.")
    if OUT.exists():
        raise SystemExit(f"{OUT.relative_to(ROOT)} exists: the test set has already been used. Not re-running.")
    cfg = load_config()
    model, classes, prep = load_model()
    assert classes == CLASSES
    test = cfg["split"]["test"]
    ds = HandDataset(test, clahe=prep.get("clahe", False))
    y, pred, probs = predict(model, ds, "cpu")
    cm = confusion(y, pred, len(CLASSES))
    acc = float((y == pred).mean())
    per_class = {c: float(cm[k, k] / max(cm[k].sum(), 1)) for k, c in enumerate(CLASSES)}
    confident = probs.max(1) >= 0.85
    print(f"test {test}: {len(y)} images, accuracy {acc:.1%}")
    print("per class: " + "  ".join(f"{c} {a:.0%}" for c, a in per_class.items()))
    print(f"frames at >= 85% confidence: {confident.mean():.0%} of images, "
          f"{(y == pred)[confident].mean():.1%} of those correct")
    print("confusion (rows = true, columns = predicted):\n" + "\n".join(
        f"{c:>5} " + " ".join(f"{v:4d}" for v in row) for c, row in zip(CLASSES, cm)))
    OUT.write_text(json.dumps({
        "time": time.strftime("%Y-%m-%d %H:%M:%S"), "sessions": test, "images": int(len(y)), "accuracy": acc,
        "per_class": per_class, "confusion": cm.tolist(),
        "confident_fraction": float(confident.mean()), "confident_accuracy": float((y == pred)[confident].mean()),
    }, indent=2) + "\n")
    plots.confusion_matrix(cm, CLASSES, FIGS / "confusion_test.png", f"Final test {test}: {acc:.1%}")
    plots.per_class(per_class, FIGS / "per_class_test.png", "Final test accuracy per class")
    plots.mistakes(ds.images, y, pred, probs, CLASSES, FIGS / "mistakes_test.png")
    print(f"saved {OUT.relative_to(ROOT)} and figures in {FIGS.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
