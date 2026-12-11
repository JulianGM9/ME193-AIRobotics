"""Report figures for the model trade study (data: results/stage2 and results/stage3 scores.md).

    ../.venv/bin/python tools/plot_model_choice.py     # -> docs/figures/model_*.png
"""

from pathlib import Path

import matplotlib.pyplot as plt

OUT = Path(__file__).resolve().parent.parent / "docs" / "figures"
INK, INK2, GRID, MUTED = "#191919", "#666666", "#e6e6e6", "#9a9a9a"
BLUE, ORANGE, AQUA, YELLOW = "#257de0", "#f47230", "#00b894", "#f2a600"
CHOSEN = "Qwen3.5-0.8B Q4_0"

plt.rcParams.update({"font.family": "Helvetica Neue", "font.size": 11, "axes.edgecolor": GRID,
                     "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2,
                     "axes.spines.top": False, "axes.spines.right": False})

# Stage 2: 21 commands, no grammar, llama-bench/llama-server on the UNO Q (3 threads).
# (name, median s per command, correct of 21, peak RAM MB, label offset)
STAGE2 = [
    ("Qwen2.5-0.5B Q4_0", 5.20, 5, 543, (8, -14)),
    ("Qwen2.5-0.5B Q4_K_M", 5.34, 6, 606, (8, 14)),
    ("Gemma-3-1B Q4_0", 9.90, 7, 1050, (10, 0)),
    (CHOSEN, 10.30, 14, 1157, (-10, 10)),
    ("Qwen2.5-1.5B Q4_0", 14.56, 16, 1218, (-10, 10)),
]

# Stage 3: 22 commands. (label, correct, wrong plan, rejected, invalid JSON, median s, peak MB)
STAGE3 = [
    ("Qwen2.5-0.5B + grammar", 6, 13, 3, 0, 4.72, 596),
    ("Qwen3.5-0.8B, no grammar", 15, 4, 1, 2, 10.77, 1172),
    ("Qwen3.5-0.8B + grammar  (chosen)", 16, 6, 0, 0, 10.32, 1224),
    ("Qwen2.5-1.5B + grammar", 17, 5, 0, 0, 14.41, 1282),
]


def tradeoff():
    fig, ax = plt.subplots(figsize=(7.5, 4.8), dpi=200)
    ax.grid(color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    for name, med, ok, peak, (dx, dy) in STAGE2:
        chosen = name == CHOSEN
        pct = 100 * ok / 21
        ax.scatter(med, pct, s=150 if chosen else 90, color=BLUE if chosen else MUTED,
                   edgecolor="white", linewidth=2, zorder=3)
        ax.annotate(f"{name}\n{ok}/21 correct · {peak / 1000:.2f} GB peak", (med, pct),
                    xytext=(dx, dy), textcoords="offset points", fontsize=9.5,
                    ha="left" if dx > 0 else "right", va="center", color=INK,
                    fontweight="bold" if chosen else "normal")
    ax.annotate("better", xy=(4.3, 97), xytext=(6.0, 84), color=INK2, fontsize=9.5,
                arrowprops=dict(arrowstyle="->", color=INK2, lw=1.2), ha="center")
    ax.set_xlim(3.5, 16.5)
    ax.set_ylim(0, 100)
    ax.set_xlabel("Median time per command on the UNO Q (s), lower is faster")
    ax.set_ylabel("Commands planned correctly (%)")
    ax.set_title("Round 1 screening: accuracy vs speed, 5 models (no grammar)",
                 loc="left", color=INK, fontsize=12.5, fontweight="bold", pad=12)
    fig.tight_layout()
    fig.savefig(OUT / "model_tradeoff.png")


def outcomes():
    fig, ax = plt.subplots(figsize=(8.5, 3.6), dpi=200)
    parts = [("Correct", BLUE), ("Wrong plan", ORANGE), ("Rejected by validator", AQUA),
             ("Invalid JSON", YELLOW)]
    for y, (label, *counts, med, peak) in enumerate(STAGE3):
        left = 0
        for n, (_, color) in zip(counts, parts):
            if n:
                ax.barh(y, n, left=left, height=0.62, color=color, edgecolor="white", linewidth=2)
                ax.text(left + n / 2, y, str(n), ha="center", va="center", fontsize=9.5,
                        color="white" if color == BLUE else INK)
            left += n
        ax.text(22.6, y, f"{med:.1f} s median · {peak / 1000:.2f} GB", va="center",
                fontsize=9.5, color=INK2)
    ax.set_yticks(range(len(STAGE3)), [s[0] for s in STAGE3])
    for t in ax.get_yticklabels():
        if "chosen" in t.get_text():
            t.set_fontweight("bold")
            t.set_color(INK)
    ax.set_xlim(0, 22)
    ax.set_xticks([0, 5, 10, 15, 20])
    ax.set_xlabel("Commands out of 22")
    ax.spines["left"].set_visible(False)
    ax.tick_params(axis="y", length=0)
    ax.invert_yaxis()
    ax.legend([plt.Rectangle((0, 0), 1, 1, color=c) for _, c in parts], [p for p, _ in parts],
              ncol=4, frameon=False, fontsize=9.5, loc="lower left", bbox_to_anchor=(0, 1.0))
    ax.set_title("Round 2: what the JSON grammar changes (22 commands)", loc="left",
                 color=INK, fontsize=12.5, fontweight="bold", pad=28)
    fig.tight_layout()
    fig.savefig(OUT / "model_outcomes.png")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    tradeoff()
    outcomes()
    print("wrote", *sorted(p.name for p in OUT.glob("model_*.png")))
