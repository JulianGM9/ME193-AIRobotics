"""13x8 frames for the UNO Q's built-in LED matrix (DECISIONS.md D29).

numpy only, so the board's Python can build the same frames and send them to the sketch over the Bridge.
A frame is a uint8 array of shape (8, 13): 8 rows, 13 columns, 1 = LED on.

Layout:   rows 0-5  icon, or while entering the code: one 3x5 digit per code position (slots(), D35)
          row  6    hold bar: fills as a prediction is held (how close a digit is to being confirmed)
          row  7    three progress pips, one per code digit: ### entered, #.# in progress, off = not reached
"""
import numpy as np

ROWS, COLS = 8, 13

GLYPHS = {  # 3x5 font
    "0": ["###", "#.#", "#.#", "#.#", "###"],
    "1": [".#.", "##.", ".#.", ".#.", "###"],
    "2": ["###", "..#", "###", "#..", "###"],
    "3": ["###", "..#", "###", "..#", "###"],
    "4": ["#.#", "#.#", "###", "..#", "..#"],
    "5": ["###", "#..", "###", "..#", "###"],
    "6": ["###", "#..", "###", "#.#", "###"],
    "7": ["###", "..#", ".#.", ".#.", ".#."],
    "8": ["###", "#.#", "###", "#.#", "###"],
    "9": ["###", "#.#", "###", "..#", "###"],
    "?": ["###", "..#", ".##", "...", ".#."],
    "-": ["...", "...", "###", "...", "..."],
}
ICONS = {
    "lock":  [".###.", "#...#", "#####", "##.##", "##.##", "#####"],
    "open":  [".###.", "#...#", "#....", "#####", "##.##", "#####"],
    "check": ["......#", ".....#.", "#...#..", ".#.#...", "..#...."],
    "cross": ["#...#", ".#.#.", "..#..", ".#.#.", "#...#"],
    "clear": ["#######", "#.....#", "#.....#", "#.....#", "#######"],  # empty paper: take your hand away
}


def _bits(rows):
    return np.array([[c == "#" for c in r] for r in rows], dtype=np.uint8)


def _place(frame, bits, top=0):
    """Draw bits horizontally centered in the icon area, starting at row `top`."""
    h, w = bits.shape
    left = (COLS - w) // 2
    frame[top:top + h, left:left + w] |= bits


def blank():
    return np.zeros((ROWS, COLS), dtype=np.uint8)


def icon(name):
    f = blank()
    _place(f, _bits(ICONS[name]), top=0 if len(ICONS[name]) == 6 else 1)
    return f


def text(s):
    """Up to 3 glyphs, 1 column apart (3 x 3 + 2 = 11 columns)."""
    f = blank()
    bits = np.hstack([np.hstack([_bits(GLYPHS[c]), np.zeros((5, 1), np.uint8)]) for c in s])[:, :-1]
    _place(f, bits, top=0)
    return f


def slots(chars):
    """Up to 3 glyphs at fixed positions, columns 1-3, 5-7 and 9-11: each sits right above its progress pip.
    None (or a missing entry) leaves that position dark."""
    f = blank()
    for k, c in enumerate(chars[:3]):
        if c is not None:
            f[0:5, 1 + 4 * k:4 + 4 * k] = _bits(GLYPHS[c])
    return f


def with_bars(f, hold=0.0, done=0, current=None):
    """Add the hold bar (0-1) and the progress pips: `done` digits entered, pip `current` in progress."""
    f = f.copy()
    f[6, :int(hold * COLS)] = 1  # full only when confirmed
    for k in range(3):
        cols = slice(1 + 4 * k, 4 + 4 * k)  # pips at columns 1-3, 5-7, 9-11
        if k < done:
            f[7, cols] = 1
        elif k == current:
            f[7, [1 + 4 * k, 3 + 4 * k]] = 1  # in progress: the two ends (a lone middle LED looked like a stray dot)
    return f


def to_rows(f):
    """Printable form, for tests and debugging."""
    return ["".join("#" if v else "." for v in r) for r in f]
