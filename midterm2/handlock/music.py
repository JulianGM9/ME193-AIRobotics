"""Lock events -> notes, from configs/midi.yaml (DECISIONS.md D36). No MIDI code here, so it is testable anywhere.

A digit maps to one note or a chord, written as note names: "C4" (middle C = MIDI 60), "F#4", "Bb3",
or a list of them for a chord. Digits can map to any notes in any order.
"""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MIDI_YAML = ROOT / "configs" / "midi.yaml"
STEPS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def note_number(name):
    """'C4' -> 60, 'A4' -> 69, 'F#4' -> 66, 'Bb3' -> 58. Integers pass through."""
    if isinstance(name, int):
        return name
    name = name.strip()
    step, rest = STEPS[name[0].upper()], name[1:]
    while rest and rest[0] in "#b":
        step += 1 if rest[0] == "#" else -1
        rest = rest[1:]
    return 12 * (int(rest) + 1) + step


def load_music(path=MIDI_YAML):
    cfg = yaml.safe_load(Path(path).read_text())
    digits = {}
    for d, notes in cfg["digits"].items():
        notes = notes if isinstance(notes, list) else [notes]
        digits[str(d)] = [note_number(n) for n in notes]
    return {**cfg, "digits": digits}


class EventPlayer:
    """player(event) plays what midi.yaml says for that lock event (lockfsm.Lock's events callback)."""

    def __init__(self, music, out):
        self.music, self.out = music, out

    def notes_for(self, event):
        if event.get("type") == "digit":
            return self.music["digits"].get(event["digit"], [])
        return []

    def __call__(self, event):
        notes = self.notes_for(event)
        if notes:
            self.out.play(notes, self.music.get("seconds", 0.6), self.music.get("velocity", 100))
        return notes


def music_out_is_iac(argv, path=MIDI_YAML):
    """--iac / --source on the command line win; otherwise midi.yaml's output (default: iac)."""
    if "--source" in argv:
        return False
    return "--iac" in argv or yaml.safe_load(Path(path).read_text()).get("output", "iac") == "iac"
