"""Training loop (DECISIONS.md D7).

This is the m & b exercise scaled up: the network has 88,071 parameters instead of 2,
autograd computes d(loss)/d(parameter) for all of them instead of us doing it by hand,
and Adam takes the downhill step instead of `m -= lr * dm`.
"""
import copy

import numpy as np
import torch
import torch.nn.functional as F
from torch.utils.data import DataLoader

from handlock.dataset import HandDataset
from handlock.model import FingerCNN


def pick_device(name="auto"):
    if name == "auto":
        return "mps" if torch.backends.mps.is_available() else "cpu"
    return name


def run_epoch(model, loader, device, opt=None):
    """One pass over the loader. With an optimizer it trains; without one it only measures.

    Returns (mean loss, accuracy).
    """
    training = opt is not None
    model.train(training)  # dropout on while training, off while measuring
    total_loss, correct, n = 0.0, 0, 0
    with torch.set_grad_enabled(training):
        for x, y in loader:
            x, y = x.to(device), y.to(device)
            logits = model(x)  # forward pass: (batch, 7) scores
            loss = F.cross_entropy(logits, y)  # softmax + -log(probability of the true class), averaged
            if training:
                opt.zero_grad()  # gradients add up by default, so clear the last batch's
                loss.backward()  # backpropagation: d(loss)/d(every weight), via the chain rule
                opt.step()  # gradient descent: move every weight a little downhill
            total_loss += loss.item() * len(y)
            correct += (logits.argmax(1) == y).sum().item()
            n += len(y)
    return total_loss / n, correct / n


@torch.no_grad()
def predict(model, dataset, device, batch=256):
    """(true labels, predicted labels, softmax probabilities (N, 7)) for a dataset, without augmentation."""
    model.eval()
    probs = []
    for x, _ in DataLoader(dataset, batch_size=batch):
        probs.append(F.softmax(model(x.to(device)), dim=1).cpu())
    probs = torch.cat(probs).numpy()
    return dataset.labels, probs.argmax(1), probs


def train(cfg, log=print):
    """Train on cfg.split.train, keep the epoch with the lowest validation loss.

    With no validation sessions (the final model, D26) it trains for cfg.train.epochs and keeps the last epoch.
    Returns (model on the CPU, history list of per-epoch dicts, kept epoch number).
    """
    device = pick_device(cfg["train"]["device"])
    torch.manual_seed(cfg["train"]["seed"])
    clahe = cfg["preprocess"]["clahe"]
    train_set = HandDataset(cfg["split"]["train"], cfg["augment"], seed=cfg["train"]["seed"], clahe=clahe)
    val_set = HandDataset(cfg["split"]["val"], clahe=clahe) if cfg["split"]["val"] else None
    train_loader = DataLoader(train_set, batch_size=cfg["train"]["batch"], shuffle=True)
    val_loader = DataLoader(val_set, batch_size=256) if val_set else None
    assert not val_set or val_set.aspect == train_set.aspect, "training and validation use different box shapes"
    log(f"device {device}, box {train_set.aspect}, input {train_set.input_wh}: "
        f"{len(train_set)} training images {cfg['split']['train']}, "
        f"{len(val_set) if val_set else 0} validation images {cfg['split']['val']}")

    model = FingerCNN(train_set.input_wh, dropout=cfg["model"]["dropout"]).to(device)
    opt = torch.optim.Adam(model.parameters(), lr=cfg["train"]["lr"], weight_decay=cfg["train"]["weight_decay"])
    history, best, best_state = [], None, None
    for epoch in range(1, cfg["train"]["epochs"] + 1):
        train_loss, train_acc = run_epoch(model, train_loader, device, opt)
        val_loss, val_acc = run_epoch(model, val_loader, device) if val_loader else (None, None)
        history.append({"epoch": epoch, "train_loss": train_loss, "train_acc": train_acc,
                        "val_loss": val_loss, "val_acc": val_acc})
        mark = ""
        if val_loader is None or best is None or val_loss < history[best - 1]["val_loss"]:
            best, best_state, mark = epoch, copy.deepcopy(model.state_dict()), "  *best" if val_loader else ""
        val_text = f"   val loss {val_loss:.3f} acc {val_acc:6.1%}" if val_loader else ""
        log(f"epoch {epoch:3d}  train loss {train_loss:.3f} acc {train_acc:6.1%}{val_text}{mark}")
    model.load_state_dict(best_state)
    return model.cpu(), history, best


def confusion(y_true, y_pred, n_classes):
    """cm[i, j] = how many images of true class i were predicted as class j."""
    cm = np.zeros((n_classes, n_classes), dtype=int)
    np.add.at(cm, (y_true, y_pred), 1)
    return cm
