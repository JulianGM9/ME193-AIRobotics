"""Help choose the unlock code from held-out accuracy (Phase 5, DECISIONS.md D28).

Run from midterm2/:
  ../.venv/bin/python scripts/choose_code.py                          # reports/crossval_rot20.json
  ../.venv/bin/python scripts/choose_code.py reports/crossval.json    # another cross-validation run

Pools the confusion matrices of every cross-validation fold: each image was scored by a model that never
trained on its session, so these are honest numbers (unlike accuracy on the training data).
For each digit it shows
  read right   how often that digit is read correctly: low = you'll fail to open your own lock
  misread as   what it gets mistaken for
  stand-ins    other gestures read AS this digit: high = someone showing the wrong fingers might still pass it
"""
import json
import sys
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[1]
DIGITS = ["1", "2", "3", "4", "5"]


def main():
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "reports" / "crossval_rot20.json"
    report = json.loads(path.read_text())
    folds = report["folds"]
    cm = sum(np.array(f["confusion"]) for f in folds)
    classes = ["none", "0"] + DIGITS
    print(f"{path.name}: {len(folds)} held-out sessions ({', '.join(f['held_out'] for f in folds)}), "
          f"{cm.sum()} images\n")
    print(f"{'digit':>5}  {'read right':>10}  {'misread as':<28}  stand-ins (other gestures read as it)")
    acc = {}
    for c in DIGITS:
        k = classes.index(c)
        acc[c] = cm[k, k] / cm[k].sum()
        wrong = sorted(((cm[k, j], classes[j]) for j in range(len(classes)) if j != k and cm[k, j]), reverse=True)
        stand = sorted(((cm[j, k], classes[j]) for j in range(len(classes)) if j != k and cm[j, k]), reverse=True)
        print(f"{c:>5}  {acc[c]:>10.0%}  "
              f"{', '.join(f'{n}:{int(m)}' for m, n in wrong[:3]):<28}  "
              + ", ".join(f"{n}:{int(m)}" for m, n in stand[:3]))

    print("\nPer-frame accuracy understates the lock: a digit needs 8 confident frames in a row, so isolated "
          "mistakes are filtered out,\nbut a digit that is read wrong *consistently* (e.g. a 4 held at an angle "
          "that looks like 5) still fails or gets through.")
    print("These models never saw S07 (the lock spot); the final model trained on it too, so expect it to do better.")

    lock_yaml = ROOT / "configs" / "lock.yaml"
    code = yaml.safe_load(lock_yaml.read_text()).get("code") if lock_yaml.exists() else None
    if code:
        code = [str(c) for c in code]
        print(f"\nconfigs/lock.yaml code: {'-'.join(code)}   per-digit held-out accuracy: "
              + "  ".join(f"{c} {acc[c]:.0%}" for c in code))
        weak = sorted({c for c in code if acc[c] < 0.8})
        if weak:
            print(f"  weak digit(s) {', '.join(weak)}: expect more failed attempts with your own hand")


if __name__ == "__main__":
    main()
