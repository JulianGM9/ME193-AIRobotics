"""Dataset layout on disk (PLAN.md "Data", DECISIONS.md D1, D5).

  data/raw/<session>/<class>/<session>_<class>_<nnnn>.png   192x108 grayscale, raw 0-255
  data/sessions.csv                                         one row per capture session
"""
import csv
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
SESSIONS_CSV = ROOT / "data" / "sessions.csv"

CLASSES = ["none", "0", "1", "2", "3", "4", "5"]  # index in this list = the network's output index
SESSION_FIELDS = ["session", "person", "hand", "lighting", "notes", "date"]


def read_sessions():
    if not SESSIONS_CSV.exists():
        return []
    with SESSIONS_CSV.open(newline="") as f:
        return list(csv.DictReader(f))


def next_session_id():
    ids = [int(r["session"][1:]) for r in read_sessions()]
    return f"S{max(ids, default=0) + 1:02d}"


def add_session(session, person, hand, lighting, notes):
    new = not SESSIONS_CSV.exists()
    SESSIONS_CSV.parent.mkdir(parents=True, exist_ok=True)
    with SESSIONS_CSV.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SESSION_FIELDS)
        if new:
            w.writeheader()
        w.writerow({"session": session, "person": person, "hand": hand, "lighting": lighting,
                    "notes": notes, "date": date.today().isoformat()})


def class_files(session, cls):
    return sorted((RAW / session / cls).glob("*.png"))


def counts(sessions=None):
    """{class: number of images} over the given sessions (all sessions on disk if None)."""
    dirs = [RAW / s for s in sessions] if sessions is not None else sorted(RAW.glob("S*"))
    return {c: sum(len(list((d / c).glob("*.png"))) for d in dirs) for c in CLASSES}
