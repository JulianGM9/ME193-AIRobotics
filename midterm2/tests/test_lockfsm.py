"""Replay whole attempts through the state machine, one simulated 30 fps frame at a time."""
import pytest

from handlock import matrix
from handlock.hardware import SimHardware
from handlock.lockfsm import CLEAR, FAIL, IDLE, LOCKOUT, READ, UNLOCKED, Lock, LockConfig

DT = 1 / 30


class Run:
    def __init__(self, code=(5, 2, 5), **kw):
        self.hw, self.records, self.t = SimHardware(), [], 0.0
        self.lock = Lock(LockConfig.from_dict({"code": list(code), **kw}), self.hw, self.records.append)

    def frames(self, label, n, conf=0.99):
        for _ in range(n):
            self.t += DT
            self.lock.step(self.t, label, conf)

    def press(self):
        self.t += DT
        self.lock.step(self.t, "none", 0.99, button=True)

    def wait(self, seconds):
        self.frames("none", int(seconds / DT) + 1)

    def enter(self, digits):
        self.press()
        for d in digits:
            self.frames("none", 5)
            self.frames(str(d), 8)


def test_right_code_opens_and_relocks():
    r = Run()
    r.enter([5, 2, 5])
    assert r.lock.state == UNLOCKED and r.hw.target == 90
    assert r.records[-1]["result"] == "unlocked" and r.records[-1]["entered"] == "525"
    r.wait(15)
    assert r.lock.state == IDLE and r.hw.target == 0


def test_button_relocks_early():
    r = Run()
    r.enter([5, 2, 5])
    r.press()
    assert r.lock.state == IDLE and r.hw.target == 0


def test_wrong_code_reads_all_three_digits_first():
    r = Run()
    r.enter([1, 2])  # first digit already wrong, but the lock keeps reading
    assert r.lock.state == CLEAR
    r.frames("none", 5)
    r.frames("5", 8)
    assert r.lock.state == FAIL and r.hw.target == 0
    assert r.records[-1]["result"] == "wrong_code"


def test_digit_needs_consecutive_confident_frames():
    r = Run()
    r.press()
    r.frames("none", 5)
    r.frames("5", 7)
    r.frames("4", 1)          # one flicker restarts the count
    r.frames("5", 7)
    r.frames("5", 1, conf=0.6)  # so does one unsure frame
    r.frames("5", 7)
    assert r.lock.state == READ and r.lock.attempt.digits == []
    r.frames("5", 1)
    assert [d["digit"] for d in r.lock.attempt.digits] == ["5"]


def test_hand_held_still_cannot_count_twice():
    r = Run(code=(5, 5, 5))
    r.press()
    r.frames("none", 5)
    r.frames("5", 200)  # never cleared: only one digit
    assert len(r.lock.attempt.digits) == 1 and r.lock.state == CLEAR


def test_fist_deletes_last_digit():
    r = Run()
    r.enter([5, 3])  # 3 is a mistake
    r.frames("none", 5)
    r.frames("0", 8)
    assert r.lock.state == CLEAR and [d["digit"] for d in r.lock.attempt.digits] == ["5"]
    for d in [2, 5]:
        r.frames("none", 5)
        r.frames(str(d), 8)
    assert r.lock.state == UNLOCKED
    assert r.records[-1]["entered"] == "525" and r.records[-1]["deleted"] == "3"


def test_fist_with_nothing_entered_does_nothing():
    r = Run()
    r.press()
    r.frames("none", 5)
    r.frames("0", 8)
    assert r.lock.state == CLEAR and r.lock.attempt.digits == [] and not r.records


def test_digit_timeout():
    r = Run(digit_timeout=10)
    r.press()
    r.wait(10.1)
    assert r.lock.state == IDLE and r.records[-1]["result"] == "timeout"


def test_no_timeout_by_default_button_cancels():
    r = Run()
    r.enter([5])
    r.wait(120)
    assert r.lock.state == READ and not r.records  # still waiting for digit 2 after 2 minutes
    r.press()
    assert r.lock.state == IDLE and r.records[-1]["result"] == "cancelled_button"


def test_lockout_after_three_wrong_codes_and_doubling():
    r = Run()
    for _ in range(3):
        r.enter([1, 1, 1])
        r.wait(2)
    assert r.lock.state == LOCKOUT
    r.press()  # the button does nothing during a lockout
    r.wait(29)
    assert r.lock.state == LOCKOUT
    r.wait(1.1)
    assert r.lock.state == IDLE
    for _ in range(3):
        r.enter([1, 1, 1])
        r.wait(2)
    assert r.lock.state == LOCKOUT and r.lock.until - r.t == pytest.approx(60, abs=0.2)
    r.wait(60.1)
    r.enter([5, 2, 5])  # the right code resets the counters
    assert r.lock.state == UNLOCKED and r.lock.lockout_length() == 30


def test_matrix_frames():
    r = Run()
    assert matrix.to_rows(r.hw.frame) == matrix.to_rows(matrix.icon("lock"))
    r.enter([5])
    r.frames("none", 5)
    r.frames("2", 4)
    rows = matrix.to_rows(r.hw.frame)
    assert rows[:5] == matrix.to_rows(matrix.slots(["5", "2"]))[:5]  # entered 5, live reading 2
    assert rows[6] == "######......."   # hold bar half full (4 of 8 frames)
    assert rows[7] == ".###.#.#....."   # digit 1 done, digit 2 in progress
    r.frames("2", 4)  # confirmed: now waiting for empty paper before digit 3
    r.frames("none", 2)
    rows = matrix.to_rows(r.hw.frame)
    assert rows[:5] == matrix.to_rows(matrix.slots(["5", "2", "-"]))[:5]
    assert rows[7] == ".###.###.#.#."


def test_bad_codes_rejected():
    for code in ([1, 2], [0, 1, 2], [1, 2, 6], [1] * 9, None):
        with pytest.raises(ValueError):
            LockConfig.from_dict({"code": code})


def test_eight_digit_code():
    code = [5, 2, 1, 5, 2, 2, 1, 5]
    r = Run(code=code, digit_timeout=10)
    assert r.lock.cfg.total_timeout == 80  # 10 s per digit
    r.enter(code[:5])
    rows = matrix.to_rows(r.hw.frame)
    assert rows[:5] == matrix.to_rows(matrix.slots(["5", "2", "-"]))[:5]  # last two entered, then the current slot
    assert rows[7] == "..#####......"  # 5 of 8 entered: one LED per digit (8 with gaps would need 15 columns)
    for d in code[5:]:
        r.frames("none", 5)
        r.frames(str(d), 8)
    assert r.lock.state == UNLOCKED and r.records[-1]["entered"] == "52152215"


def test_eight_digit_wrong_code_reads_everything():
    r = Run(code=[5, 2, 1, 5, 2, 2, 1, 5])
    r.enter([5, 2, 1, 5, 2, 2, 1, 1])
    assert r.lock.state == FAIL and len(r.records[-1]["digits"]) == 8


def test_code_length_limits():
    LockConfig.from_dict({"code": [1] * 8})
    for code in ([1] * 9, [1, 2]):
        with pytest.raises(ValueError):
            LockConfig.from_dict({"code": code})
