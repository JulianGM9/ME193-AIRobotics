"""Figures for RESULTS.md and the video (reports/figures/)."""
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from handlock.dataset import augment


def curves(history, best, path):
    ep = [h["epoch"] for h in history]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4))
    has_val = history[0]["val_loss"] is not None
    a1.plot(ep, [h["train_loss"] for h in history], label="train (augmented)")
    a2.plot(ep, [100 * h["train_acc"] for h in history], label="train (augmented)")
    if has_val:
        a1.plot(ep, [h["val_loss"] for h in history], label="validation")
        a2.plot(ep, [100 * h["val_acc"] for h in history], label="validation")
    a1.set(title="Cross-entropy loss", xlabel="epoch")
    a2.set(title="Accuracy (%)", xlabel="epoch", ylim=(0, 101))
    for a in (a1, a2):
        a.axvline(best, color="gray", ls=":", label=f"kept: epoch {best}")
        a.legend()
        a.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def confusion_matrix(cm, classes, path, title):
    rates = cm / np.maximum(cm.sum(1, keepdims=True), 1)
    fig, ax = plt.subplots(figsize=(6.5, 5.5))
    ax.imshow(rates, cmap="Blues", vmin=0, vmax=1)
    for i in range(len(classes)):
        for j in range(len(classes)):
            if cm[i, j]:
                ax.text(j, i, cm[i, j], ha="center", va="center", color="white" if rates[i, j] > 0.5 else "black")
    ax.set(xticks=range(len(classes)), yticks=range(len(classes)), xticklabels=classes, yticklabels=classes,
           xlabel="predicted", ylabel="true", title=title)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def per_class(acc, path, title):
    fig, ax = plt.subplots(figsize=(7, 3.5))
    names = list(acc)
    bars = ax.bar(names, [100 * acc[c] for c in names], color="#4a7ab5")
    ax.bar_label(bars, fmt="%.0f")
    ax.set(ylim=(0, 105), ylabel="accuracy (%)", xlabel="class", title=title)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def augmentation_grid(images, labels, classes, cfg, path, n_aug=5, seed=1):
    rng = np.random.default_rng(seed)
    picks = [np.flatnonzero(labels == k)[len(np.flatnonzero(labels == k)) // 2] for k in range(len(classes))]
    fig, axes = plt.subplots(len(picks), n_aug + 1, figsize=(2.2 * (n_aug + 1), 1.35 * len(picks)))
    for r, i in enumerate(picks):
        row = [images[i]] + [augment(images[i], rng, cfg) for _ in range(n_aug)]
        for c, img in enumerate(row):
            axes[r, c].imshow(img, cmap="gray", vmin=0, vmax=255)
            axes[r, c].set_xticks([])
            axes[r, c].set_yticks([])
        axes[r, 0].set_ylabel(classes[labels[i]], rotation=0, labelpad=20, fontsize=12)
    axes[0, 0].set_title("original")
    for c in range(1, n_aug + 1):
        axes[0, c].set_title(f"augmented {c}")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def mistakes(images, y_true, y_pred, probs, classes, path, n=24):
    wrong = np.flatnonzero(y_true != y_pred)[:n]
    if len(wrong) == 0:
        return False
    cols = 6
    rows = int(np.ceil(len(wrong) / cols))
    fig, axes = plt.subplots(rows, cols, figsize=(2.4 * cols, 1.7 * rows), squeeze=False)
    for ax in axes.flat:
        ax.axis("off")
    for ax, i in zip(axes.flat, wrong):
        ax.imshow(images[i], cmap="gray", vmin=0, vmax=255)
        ax.set_title(f"true {classes[y_true[i]]} -> {classes[y_pred[i]]} ({probs[i].max():.0%})", fontsize=9)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return True
