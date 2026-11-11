from handlock.music import EventPlayer, load_music, note_number
from tests.test_lockfsm import Run


def test_note_names():
    assert [note_number(n) for n in ("C4", "A4", "F#4", "Bb3", "C-1", 64)] == [60, 69, 66, 58, 0, 64]


class FakeOut:
    def __init__(self):
        self.played = []

    def play(self, notes, seconds, velocity):
        self.played.append(notes)


def test_confirmed_digits_play_their_notes(tmp_path):
    cfg = tmp_path / "midi.yaml"
    cfg.write_text("digits: {1: C4, 2: D4, 3: [E4, G4, B4], 4: G4, 5: A4}\n")
    out = FakeOut()
    r = Run()
    r.lock.events = EventPlayer(load_music(cfg), out)
    r.enter([5, 3, 1])  # a wrong code still plays every confirmed digit
    assert out.played == [[69], [64, 67, 71], [60]]


def test_lock_events_in_order():
    events = []
    r = Run()
    r.lock.events = events.append
    r.enter([5, 2, 5])
    assert [e["type"] for e in events] == ["start", "digit", "digit", "digit", "end"]
    assert [e.get("digit") for e in events[1:4]] == ["5", "2", "5"] and events[-1]["result"] == "unlocked"
