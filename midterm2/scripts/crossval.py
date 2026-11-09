"""Leave-one-session-out cross-validation over the train + validation sessions (D26).

Run from midterm2/:
  ../.venv/bin/python scripts/crossval.py                       # current config
  ../.venv/bin/python scripts/crossval.py augment.illum_p=0.0   # with config overrides

Each session is held out once; a model is trained on the others and scored on it.
The locked test session is never used. Writes reports/crossval.json.
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from handlock.config import load_config
from handlock.data import CLASSES, read_sessions
from handlock.dataset import HandDataset
from handlock.train import confusion, predict, train

ROOT = Path(__file__).resolve().parents[1]


def main():
    cfg = load_config(sys.argv[1:])
    sessions = cfg["split"]["train"] + cfg["split"]["val"]
    lighting = {r["session"]: r["lighting"] for r in read_sessions()}
    rows = []
    for held_out in sessions:
        fold = load_config(sys.argv[1:])
        fold["split"]["train"] = [s for s in sessions if s != held_out]
        fold["split"]["val"] = [held_out]
        model, history, best = train(fold, log=lambda *a: None)
        ds = HandDataset([held_out], clahe=fold["preprocess"]["clahe"])
        y, pred, _ = predict(model, ds, "cpu")
        cm = confusion(y, pred, len(CLASSES))
        per_class = {c: float(cm[k, k] / max(cm[k].sum(), 1)) for k, c in enumerate(CLASSES)}
        rows.append({"held_out": held_out, "lighting": lighting.get(held_out, ""), "accuracy": float((y == pred).mean()),
                     "best_epoch": best, "per_class": per_class, "confusion": cm.tolist()})
        print(f"held out {held_out} ({lighting.get(held_out, '')}): {rows[-1]['accuracy']:.1%}  "
              + " ".join(f"{c}:{a:.0%}" for c, a in per_class.items()), flush=True)
    mean = float(np.mean([r["accuracy"] for r in rows]))
    print(f"mean over {len(rows)} folds: {mean:.1%}")
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / "crossval.json").write_text(json.dumps({"config": cfg, "mean_accuracy": mean, "folds": rows}, indent=2) + "\n")


if __name__ == "__main__":
    main()
