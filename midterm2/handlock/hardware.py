"""The lock's outputs and button, behind one small interface (DECISIONS.md D9, D30).

    show(frame)     13x8 LED-matrix frame (matrix.py)
    servo(open)     True = unlocked angle, False = locked angle
    button()        True once per press, since the last call

SimHardware draws them on screen (SPACE = button). BoardHardware sends the same calls over the UNO Q's Bridge
to the microcontroller sketch, so lockfsm.py runs unchanged on both.
"""
import cv2
import numpy as np

from handlock.matrix import COLS, ROWS


class SimHardware:
    SLEW_DEG_PER_S = 300  # MG995: about 0.2 s per 60 degrees at 5 V

    def __init__(self, locked_deg=0, open_deg=90):
        self.locked_deg, self.open_deg = locked_deg, open_deg
        self.frame = np.zeros((ROWS, COLS), np.uint8)
        self.target = self.angle = float(locked_deg)
        self._pressed = False
        self.log = []  # (what, value) for every call; tests read it

    # ---- Hardware interface ----------------------------------------------------------------------------------
    def show(self, frame):
        self.frame = frame.copy()
        self.log.append(("show", frame.copy()))

    def servo(self, open_):
        self.target = float(self.open_deg if open_ else self.locked_deg)
        self.log.append(("servo", open_))

    def button(self):
        pressed, self._pressed = self._pressed, False
        return pressed

    # ---- simulation only -------------------------------------------------------------------------------------
    def press(self):
        self._pressed = True

    def tick(self, dt):
        """Move the simulated servo toward its target at the MG995's speed."""
        step = self.SLEW_DEG_PER_S * dt
        self.angle += max(-step, min(step, self.target - self.angle))

    def render(self, height=540, width=360):
        """Panel image (BGR): the LED matrix on top, the servo below."""
        panel = np.full((height, width, 3), 25, np.uint8)
        cv2.putText(panel, "LED matrix (13x8)", (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (220, 220, 220), 2)
        pitch = (width - 40) // COLS
        y0 = 60
        cv2.rectangle(panel, (14, y0 - 6), (20 + pitch * COLS + 6, y0 + pitch * ROWS + 6), (60, 60, 60), -1)
        for r in range(ROWS):
            for c in range(COLS):
                on = self.frame[r, c]
                center = (20 + pitch * c + pitch // 2, y0 + pitch * r + pitch // 2)
                cv2.circle(panel, center, pitch // 2 - 3, (40, 40, 255) if on else (45, 45, 70), -1)

        rad = min(150, width // 2 - 60)
        hub = (width // 2, height - 110)
        cv2.putText(panel, "servo (MG995)", (20, hub[1] - rad - 35), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (220, 220, 220), 2)
        cv2.ellipse(panel, hub, (rad, rad), 0, 180, 360, (70, 70, 70), 2)
        for deg, name in ((self.locked_deg, "locked"), (self.open_deg, "open")):
            a = np.radians(180 + deg)
            cv2.putText(panel, name, (int(hub[0] + (rad + 20) * np.cos(a)) - 25, int(hub[1] + (rad + 20) * np.sin(a))),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (150, 150, 150), 1)
        a = np.radians(180 + self.angle)
        tip = (int(hub[0] + (rad - 10) * np.cos(a)), int(hub[1] + (rad - 10) * np.sin(a)))
        is_open = abs(self.angle - self.open_deg) < 1
        cv2.line(panel, hub, tip, (0, 200, 0) if is_open else (0, 165, 255), 10)
        cv2.circle(panel, hub, 14, (200, 200, 200), -1)
        cv2.putText(panel, f"{self.angle:5.1f} deg", (hub[0] - 55, hub[1] + 50), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                    (220, 220, 220), 2)
        cv2.putText(panel, "SPACE = button   q = quit", (20, height - 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                    (180, 180, 180), 1)
        return panel


class BoardHardware:
    """The real lock on the UNO Q: the same three calls, sent over the Bridge to board/fingerlock/sketch.

    bridge: arduino.app_utils.Bridge (or a stand-in in tests). Frames travel as a 104-character string of
    '0'/'1', row by row. notify() doesn't wait for an answer, so the camera loop never blocks on the MCU.
    """
    RESEND_S = 2.0  # repeat the current frame and angle: covers an MCU that (re)started after we sent them

    def __init__(self, bridge, locked_deg=0, open_deg=90):
        self.bridge, self.locked_deg, self.open_deg = bridge, locked_deg, open_deg
        self._presses = self._seen = 0
        self._bits, self._deg, self._sent = None, locked_deg, 0.0
        bridge.provide("button", self._on_button)

    def _on_button(self, count=0):  # runs on the Bridge's thread: only count
        self._presses += 1

    def show(self, frame):
        self._bits = "".join("1" if v else "0" for v in frame.ravel())
        self.bridge.notify("show", self._bits)

    def servo(self, open_):
        self._deg = self.open_deg if open_ else self.locked_deg
        self.bridge.notify("servo", int(self._deg))

    def button(self):
        pressed, self._seen = self._presses != self._seen, self._presses
        return pressed

    def refresh(self, now):
        if now - self._sent >= self.RESEND_S:
            self._sent = now
            if self._bits:
                self.bridge.notify("show", self._bits)
            self.bridge.notify("servo", int(self._deg))
