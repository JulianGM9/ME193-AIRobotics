"""Frame -> class probabilities with the trained model and its saved preprocessing (models/preprocess.json).

Shared by live.py and lock_app.py. On the UNO Q (Phase 6), an ONNX version of Classifier replaces this one;
everything around it (preprocess.py, lockfsm.py) stays identical.
"""
import json
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

from handlock.model import FingerCNN
from handlock.preprocess import blank_probs, crop_roi, is_blank, to_input, to_stored

ROOT = Path(__file__).resolve().parents[1]


def load_model():
    ck = torch.load(ROOT / "models" / "model.pt", weights_only=False)
    model = FingerCNN(ck["input_wh"], dropout=ck["config"]["model"]["dropout"])
    model.load_state_dict(ck["state_dict"])
    model.eval()
    prep = json.loads((ROOT / "models" / "preprocess.json").read_text())
    return model, ck["classes"], prep


def check_rig(rig, prep):
    """Warn if the camera box moved since training; stop if its shape no longer matches the model."""
    if [rig["name"], rig["aspect"], rig["roi"]] != [prep["camera_name"], prep["aspect"], prep["roi_xywh"]]:
        print(f"WARNING: the rig changed since training (now {rig['name']} {rig['aspect']} {rig['roi']}, trained with "
              f"{prep['camera_name']} {prep['aspect']} {prep['roi_xywh']}). Expect worse predictions until retraining.")
    if rig["aspect"] != prep["aspect"]:
        raise SystemExit("The box shape differs from the model's; retrain, or set the shape back in preview.py.")


class Classifier:
    """classifier(frame) -> (probabilities over classes, stored image, network input)."""

    def __init__(self, roi):
        self.model, self.classes, self.prep = load_model()
        self.roi = roi
        self.stored_wh = tuple(self.prep["stored_size_wh"])
        self.input_wh = tuple(self.prep["input_size_wh"])

    def __call__(self, frame):
        stored = to_stored(crop_roi(frame, self.roi), self.stored_wh)
        x = to_input(stored, self.input_wh, self.prep.get("clahe", False))
        if is_blank(stored):
            return blank_probs(self.classes), stored, x
        with torch.no_grad():
            probs = F.softmax(self.model(torch.from_numpy(x)[None, None]), dim=1)[0].numpy()  # input (1, 1, H, W)
        return probs, stored, x
