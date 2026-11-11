"""The lock's state machine (PLAN.md "Lock state machine", DECISIONS.md D8, D28-D31).

Pure logic: no camera, no torch, no OpenCV, no clock. Each video frame, the app calls

    lock.step(now, label, confidence, button)

with the time in seconds, the network's top class and its softmax probability, and whether the button was pressed.
The lock drives a Hardware object (hardware.py), which is on-screen on the Mac and the real board on the UNO Q.
Because time is passed in, tests can replay a whole attempt in microseconds.

  IDLE --button--> CLEAR(k) --"none" held--> READ(k) --digit held--> k < n: CLEAR(k+1)
                                                                    k = n: CHECK -> UNLOCKED or FAIL
  (n = the code's length, 3-8 digits, D37)
  UNLOCKED --button or unlock_seconds--> IDLE (servo closes)
  FAIL --fail_seconds--> IDLE, or LOCKOUT after max_fails wrong codes in a row (each lockout twice as long)
  During READ: a held fist (0) deletes the last digit entered -> CLEAR (D41)
  During CLEAR/READ: the button cancels the attempt -> IDLE; so does a timeout, if one is set
  (off by default since D40: an attempt waits as long as you like)
"""
from collections import Counter
from dataclasses import dataclass, field

from handlock import matrix

IDLE, CLEAR, READ, UNLOCKED, FAIL, LOCKOUT = "IDLE", "CLEAR", "READ", "UNLOCKED", "FAIL", "LOCKOUT"
CODE_DIGITS = ("1", "2", "3", "4", "5")
MIN_LEN, MAX_LEN = 3, 8
DELETE = "0"  # a held fist deletes the last digit entered (D41)
EMPTY = "none"


@dataclass
class LockConfig:
    code: tuple            # 3-8 of "1"-"5", e.g. ("5", "2", "5")
    hold_frames: int = 8   # a digit is confirmed after this many consecutive confident frames of the same class
    clear_frames: int = 5  # "none" frames needed between digits
    threshold: float = 0.85
    digit_timeout: float = None  # seconds per digit; None: no timeout (D40)
    total_timeout: float = None  # None: digit_timeout x code length (or no timeout if digit_timeout is None)
    unlock_seconds: float = 15.0
    fail_seconds: float = 2.0
    max_fails: int = 3
    lockout_seconds: float = 30.0

    @classmethod
    def from_dict(cls, d):
        d = dict(d)
        code = tuple(str(c) for c in (d.pop("code") or ()))
        if not MIN_LEN <= len(code) <= MAX_LEN or any(c not in CODE_DIGITS for c in code):
            raise ValueError(f"lock code must be {MIN_LEN}-{MAX_LEN} digits from 1-5, got {code}")
        known = cls.__dataclass_fields__
        cfg = cls(code=code, **{k: v for k, v in d.items() if k in known})
        if cfg.total_timeout is None and cfg.digit_timeout is not None:
            cfg.total_timeout = cfg.digit_timeout * len(code)
        return cfg


class Hold:
    """Counts consecutive frames where the same class is on top with probability >= threshold.

    One shaky frame (a different class, or low confidence) starts the count over. This is how single-frame
    mistakes are filtered out: the network must be confidently right for hold_frames frames in a row.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self.label, self.frames, self.confs = None, 0, []

    def update(self, label, conf, threshold):
        if conf < threshold:
            self.reset()
            return
        if label != self.label:
            self.label, self.frames, self.confs = label, 0, []
        self.frames += 1
        self.confs.append(conf)


@dataclass
class Attempt:
    start: float
    digit_start: float
    digits: list = field(default_factory=list)  # one dict per confirmed digit
    seen: Counter = field(default_factory=Counter)  # top class every frame while reading the current digit
    deleted: list = field(default_factory=list)  # digits removed with a fist, in order


class Lock:
    """events(dict) is called at each moment something happens, for listeners such as the MIDI player (D36):
         {"type": "start"}                         the button started an attempt
         {"type": "digit", "digit": "5", "k": 1}   digit k (1 to the code's length) confirmed
         {"type": "delete", "digit": "5", "k": 1}  a fist deleted digit k
         {"type": "end", "result": "unlocked"}     also wrong_code, timeout, cancelled_button
         {"type": "lockout", "seconds": 30}
    """

    def __init__(self, cfg: LockConfig, hw, log=lambda record: None, events=lambda event: None):
        self.cfg, self.hw, self.log, self.events = cfg, hw, log, events
        self.state, self.until = IDLE, 0.0
        self.fails, self.lockouts = 0, 0  # wrong codes in a row; lockouts since the last success
        self.attempt, self.hold = None, Hold()
        self._shown = None
        self.hw.servo(False)
        self._show()

    # ---- the one entry point -------------------------------------------------------------------------------
    def step(self, now, label, conf, button=False):
        if self.state == IDLE:
            if button:
                self.attempt = Attempt(start=now, digit_start=now)
                self.events({"type": "start"})
                self._go(CLEAR)
        elif self.state in (CLEAR, READ):
            self._reading(now, label, conf, button)
        elif self.state == UNLOCKED:
            if button or now >= self.until:
                self.hw.servo(False)
                self._go(IDLE)
        elif self.state == FAIL:
            if now >= self.until:
                if self.fails >= self.cfg.max_fails:
                    self.until = now + self.lockout_length()
                    self.lockouts += 1
                    self.fails = 0
                    self.events({"type": "lockout", "seconds": self.until - now})
                    self._go(LOCKOUT)
                else:
                    self._go(IDLE)
        elif self.state == LOCKOUT:
            if now >= self.until:
                self._go(IDLE)
        self._show(now)

    def lockout_length(self):
        """30 s, then 60 s, 120 s, ... until the right code is entered."""
        return self.cfg.lockout_seconds * 2 ** self.lockouts

    # ---- reading the digits --------------------------------------------------------------------------------
    def _reading(self, now, label, conf, button):
        a, cfg = self.attempt, self.cfg
        if button:
            return self._end(now, "cancelled_button")
        if ((cfg.total_timeout is not None and now - a.start > cfg.total_timeout)
                or (cfg.digit_timeout is not None and now - a.digit_start > cfg.digit_timeout)):
            return self._end(now, "timeout")
        self.hold.update(label, conf, cfg.threshold)
        h = self.hold
        if self.state == CLEAR:
            # The paper must be seen empty before each digit, so one long-held hand can't count twice
            # and the moment of changing fingers is never read as a digit.
            if h.label == EMPTY and h.frames >= cfg.clear_frames:
                self._go(READ)
            return
        a.seen[label] += 1
        if h.frames >= cfg.hold_frames:
            if h.label == DELETE:
                # Undo a misread digit. The verdict still comes only after the full code, so deleting
                # tells nobody anything about which digits were right.
                if a.digits:
                    gone = a.digits.pop()
                    a.deleted.append(gone["digit"])
                    self.events({"type": "delete", "digit": gone["digit"], "k": len(a.digits) + 1})
                a.seen = Counter()
                a.digit_start = now
                return self._go(CLEAR)
            if h.label in CODE_DIGITS:
                a.digits.append({"digit": h.label, "mean_conf": round(sum(h.confs) / len(h.confs), 4),
                                 "min_conf": round(min(h.confs), 4), "seconds": round(now - a.digit_start, 2),
                                 "frames_seen": dict(a.seen)})
                a.seen = Counter()
                a.digit_start = now
                self.events({"type": "digit", "digit": h.label, "k": len(a.digits)})
                if len(a.digits) == len(cfg.code):
                    return self._check(now)
                self._go(CLEAR)

    def _check(self, now):
        entered = tuple(d["digit"] for d in self.attempt.digits)
        if entered == self.cfg.code:
            self.fails, self.lockouts = 0, 0
            self.hw.servo(True)
            self._end(now, "unlocked", UNLOCKED, self.cfg.unlock_seconds)
        else:
            # Always read every digit before saying no, and never say which digit was wrong:
            # otherwise someone could find the code one digit at a time (5 + 5 + 5 tries instead of 125;
            # for 8 digits, 40 instead of 390,625).
            self.fails += 1
            self._end(now, "wrong_code", FAIL, self.cfg.fail_seconds)

    def _end(self, now, result, state=IDLE, hold_seconds=0.0):
        a = self.attempt
        self.log({"result": result, "entered": "".join(d["digit"] for d in a.digits),
                  "duration_s": round(now - a.start, 2), "digits": a.digits,
                  "frames_seen_last": dict(a.seen) if result != "unlocked" else {},
                  "deleted": "".join(a.deleted),
                  "fails_in_row": self.fails,
                  "lockout_next_s": self.lockout_length() if self.fails >= self.cfg.max_fails else 0})
        self.attempt = None
        self.until = now + hold_seconds
        self.events({"type": "end", "result": result})
        self._go(state)

    def _go(self, state):
        self.state = state
        self.hold.reset()

    # ---- what the user sees --------------------------------------------------------------------------------
    def frame(self, now=0.0):
        """The LED-matrix picture for the current state."""
        if self.state == IDLE:
            return matrix.icon("lock")
        if self.state == UNLOCKED:
            return matrix.icon("check")
        if self.state == FAIL:
            return matrix.icon("cross")
        if self.state == LOCKOUT:
            return matrix.text(str(min(999, int(self.until - now) + 1)))
        # Entering the code: the digits entered so far stay in their slots; the current slot shows "-" while
        # waiting for empty paper, then the digit the network currently sees ("?" if it isn't sure) (D35).
        # Only 3 slots fit, so longer codes show the last two entered + the current one (D37).
        entered, h, n = [d["digit"] for d in self.attempt.digits], self.hold, len(self.cfg.code)
        done = len(entered)
        if self.state == CLEAR:
            return matrix.with_bars(matrix.slots((entered + ["-"])[-3:]),
                                    h.frames / self.cfg.clear_frames if h.label == EMPTY else 0, done, done, n)
        seen = h.label if h.label in CODE_DIGITS + (DELETE,) else "?"
        return matrix.with_bars(matrix.slots((entered + [seen])[-3:]),
                                h.frames / self.cfg.hold_frames if seen != "?" else 0, done, done, n)

    def status(self, now=0.0):
        """One line of text describing the state, for the screen and the board's console."""
        if self.state == IDLE:
            return "LOCKED - press the button to enter the code"
        if self.state == UNLOCKED:
            return f"UNLOCKED - relocks in {self.until - now:.0f} s or on the button"
        if self.state == FAIL:
            return "WRONG CODE"
        if self.state == LOCKOUT:
            return f"LOCKED OUT - {self.until - now:.0f} s"
        k = len(self.attempt.digits) + 1
        if self.state == CLEAR:
            return f"digit {k}/{len(self.cfg.code)}: remove your hand"
        return f"digit {k}/{len(self.cfg.code)}: show fingers and hold still ({self.hold.frames}/{self.cfg.hold_frames})"

    def _show(self, now=0.0):
        f = self.frame(now)
        if self._shown is None or not (f == self._shown).all():  # send only changes (matters over the Bridge)
            self.hw.show(f)
            self._shown = f
