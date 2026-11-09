"""Images in memory + augmentation (DECISIONS.md D5, D21).

Augmentation runs on the stored uint8 image, before to_input(), and only on training images.
All sessions in one dataset must share one box shape (D23).
"""
import cv2
import numpy as np
import torch
from torch.utils.data import Dataset

from handlock.data import CLASSES, class_files
from handlock.preprocess import aspect_of_stored, input_size, to_input


def load_sessions(sessions):
    """(images uint8 (N, H, W), labels int64 (N,), paths) for every image of the given sessions."""
    images, labels, paths = [], [], []
    for s in sessions:
        for label, cls in enumerate(CLASSES):
            for p in class_files(s, cls):
                images.append(cv2.imread(str(p), cv2.IMREAD_GRAYSCALE))
                labels.append(label)
                paths.append(p)
    if not images:
        raise ValueError(f"No images in sessions {sessions}")
    if len({im.shape for im in images}) > 1:
        raise ValueError(f"Sessions {sessions} mix box shapes {sorted({im.shape for im in images})}")
    return np.stack(images), np.array(labels, dtype=np.int64), paths


def augment(img, rng, cfg):
    """One random variation of a stored uint8 image. cfg: the `augment` section of config.yaml."""
    h, w = img.shape
    angle = rng.uniform(-cfg["rotate_deg"], cfg["rotate_deg"])
    scale = 1 + rng.uniform(-cfg["scale"], cfg["scale"])
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, scale)
    m[:, 2] += rng.uniform(-cfg["shift"], cfg["shift"], 2) * (w, h)
    # REPLICATE fills the uncovered border with the nearest edge pixels: paper stays paper, and
    # fingers entering at the bottom edge simply continue, instead of a black wedge appearing.
    out = cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    if rng.random() < cfg["flip"]:
        out = out[:, ::-1]  # right hand <-> left hand (D2)
    if rng.random() < cfg["illum_p"]:
        out = out * light_field(h, w, rng, cfg["illum"])
    # Gamma bends the brightness curve. Plain brightness/contrast (a*x + b) would be undone by the
    # per-image normalization in to_input(), so it would teach the network nothing.
    gamma = rng.uniform(*cfg["gamma"])
    out = 255.0 * (out / 255.0) ** gamma
    if rng.random() < cfg["blur_p"]:
        out = cv2.GaussianBlur(out, (5, 5), 0)
    out = out + rng.normal(0, cfg["noise"], out.shape)
    return np.clip(out, 0, 255).astype(np.uint8)


def light_field(h, w, rng, strength):
    """A random smooth lighting multiplier around 1: a brightness gradient plus one soft dark or bright blob.

    Uneven light is what per-image normalization can't undo (D25), so the network has to see it in training.
    """
    yy, xx = np.mgrid[0:h, 0:w] / max(h, w)
    gx, gy = rng.uniform(-strength, strength, 2)
    field = 1 + gx * (xx - xx.mean()) * 2 + gy * (yy - yy.mean()) * 2
    cy, cx = rng.uniform(0, h / max(h, w)), rng.uniform(0, w / max(h, w))
    sigma = rng.uniform(0.15, 0.4)
    field += rng.uniform(-strength, strength) * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * sigma ** 2))
    return np.clip(field, 0.3, 1.7)


class HandDataset(Dataset):
    def __init__(self, sessions, augment_cfg=None, seed=0, clahe=False):
        self.images, self.labels, self.paths = load_sessions(sessions)
        self.aspect = aspect_of_stored(self.images[0])
        self.input_wh = input_size(self.aspect)
        self.augment_cfg = augment_cfg  # None = no augmentation (validation / test)
        self.clahe = clahe
        self.rng = np.random.default_rng(seed)

    def __len__(self):
        return len(self.labels)

    def __getitem__(self, i):
        img = self.images[i]
        if self.augment_cfg:
            img = augment(img, self.rng, self.augment_cfg)
        return torch.from_numpy(to_input(img, self.input_wh, self.clahe))[None], self.labels[i]  # (1, H, W), class
