"""Rocky Control Center: a desktop window for the board and robot.

    cd final_project
    ../.venv/bin/python tools/gui.py                  # ME193_BASE=Julian-test for the test base
    ../.venv/bin/python tools/gui.py --mic AirPods    # pick a microphone (default: the MacBook's)

What's on screen:
  - status cards: the MQTT broker, the UNO Q board, its AI model (with warmup progress) and the robot;
  - Chat: your commands and the board's replies (type, or turn on Voice and press Speak);
  - What it's doing: each stage of the current command and its plan, step by step;
  - LED matrix: a live copy of the board's 8x13 display, drawn with the board's own font;
  - Skills: everything the robot and board can do (click one for details);
  - Log: the raw MQTT messages, for debugging (collapsible).
The same MQTT traffic as tools/chat.py, which still works on its own. Only the STOP button and a
spoken "stop" talk to the Pi directly (robot/estop).
"""

import json
import os
import re
import sys
import threading
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import paho.mqtt.client as mqtt
from paho.mqtt.subscribeoptions import SubscribeOptions
from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QKeySequence, QPainter, QShortcut, QTextCursor
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout,
                             QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
                             QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSplitter, QTextBrowser,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

HOST, PORT, PATH = "test.mosquitto.org", 8080, "/mqtt"
NAME = os.environ.get("ME193_BASE", "Julian")
BASE = f"ME193/q/{NAME}"
CMD, STATUS, ROBOT, ESTOP = f"{BASE}/cmd", f"{BASE}/status", f"{BASE}/robot/", f"{BASE}/robot/estop"
TOPIC_IN_TEXT = re.compile(r"\b(ME193/[A-Za-z0-9_\-/]+)")
SPOKEN_STOP = re.compile(r"^(?:stop|halt|freeze|emergency stop|stop(?: the)? robot|e ?stop)$")
NOISY = ("heartbeat", "brain_heartbeat", "telemetry")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---------- colours (dark theme) ----------
BG, CARD, CARD2, BORDER = "#0f172a", "#1e293b", "#273449", "#334155"
TEXT, MUTED = "#e2e8f0", "#94a3b8"
BLUE, GREEN, AMBER, RED = "#3b82f6", "#22c55e", "#f59e0b", "#ef4444"
PURPLE, ORANGE, CYAN, PINK, GREY = "#a855f7", "#f97316", "#06b6d4", "#ec4899", "#64748b"
LED_ON, LED_OFF = "#38bdf8", "#1a2436"

STAGES = (("sent", "📥", "Received", "The board got your command"),
          ("thinking", "🧠", "Planning", "The AI model is turning your words into a list of skills"),
          ("planned", "🛡️", "Checked", "Safety checks passed: every skill and number is allowed"),
          ("running", "🦿", "Running", "The steps are running, one at a time"),
          ("finished", "✅", "Done", "Finished (or failed, with the reason)"))
STAGE_KEYS = [s[0] for s in STAGES]

HELP = f"""
<h2>How Rocky Control Center works</h2>
<p><b>1. You give a command</b>: type it in the big box at the bottom, or switch on
<b>🎙 Voice</b> and press <b>🎤 Speak</b>. Example: <i>stand up, wait 3 seconds, then sit down</i>.</p>
<p><b>2. The board plans it</b>: an AI model running on the Arduino UNO Q turns your words
into a list of skills. It can only choose skills from the <b>Skills</b> list.</p>
<p><b>3. Safety checks</b>: ordinary code (not AI) checks every step and number before
anything moves.</p>
<p><b>4. The robot moves</b>: the board sends one signed skill at a time to the Raspberry Pi on
the robot, which runs it and reports back.</p>
<h3>The lights at the top</h3>
<p><span style="color:{GREEN}">● green</span> = working &nbsp;
<span style="color:{AMBER}">● amber</span> = busy or warming up &nbsp;
<span style="color:{RED}">● red</span> = offline or stopped &nbsp;
<span style="color:{GREY}">● grey</span> = no news yet</p>
<p>The <b>AI model</b> needs about 2 minutes to warm up after the board starts. Wait for
<span style="color:{GREEN}">Ready</span> before sending commands.</p>
<h3>Stopping</h3>
<p><b>🛑 STOP ROBOT</b> (or Ctrl+. or saying "stop") stops the robot at once, without the AI.
The robot then stays locked until you press <b>▶ Resume</b>.</p>
"""


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------------- MQTT ----------------

class Bus(QObject):
    """paho runs its own thread; signals carry each message onto the Qt thread."""
    message = pyqtSignal(str, str, bool)
    connected = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.topics = {f"{BASE}/#"}
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"gui-{uuid.uuid4().hex[:8]}",
                             protocol=mqtt.MQTTv5, transport="websockets")
        self.c.ws_set_options(path=PATH)
        self.c.on_connect = self._on_connect
        self.c.on_disconnect = lambda *a: self.connected.emit(False)
        self.c.on_message = lambda c, u, m: self.message.emit(m.topic, m.payload.decode(errors="replace"), bool(m.retain))
        self.c.reconnect_delay_set(1, 10)

    def start(self):
        self.c.connect_async(HOST, PORT, keepalive=30)
        self.c.loop_start()

    def _on_connect(self, c, u, flags, rc, props):
        for t in self.topics:
            c.subscribe(t, options=SubscribeOptions(qos=1, noLocal=True))
        self.connected.emit(True)

    def watch(self, topic):
        if topic.startswith("ME193/") and not any(ch in topic for ch in "+#") and topic not in self.topics:
            self.topics.add(topic)
            self.c.subscribe(topic, options=SubscribeOptions(qos=1, noLocal=True))
            return True
        return False

    def publish(self, topic, text):
        self.c.publish(topic, text, qos=1)

    def stop(self):
        self.c.loop_stop()
        self.c.disconnect()


# ---------------- LED matrix mirror ----------------

def load_font():
    """The board's own 5x7 font (sketch/font5x7.h): 95 glyphs, 7 row bytes, bit 7 = leftmost."""
    try:
        with open(os.path.join(REPO, "board", "llmagent", "sketch", "font5x7.h")) as f:
            text = f.read()
    except OSError:
        return None
    rows = re.findall(r"\{\s*(0x[0-9A-Fa-f]{2}(?:\s*,\s*0x[0-9A-Fa-f]{2}){6})\s*\}", text)
    return [[int(x, 16) for x in r.split(",")] for r in rows] if len(rows) == 95 else None


class MatrixView(QWidget):
    """Draws what the board's 8x13 matrix shows, using the same steps as sketch.ino
    (static and centred if it fits, else scrolling; flash; countdown)."""
    COLS, ROWS = 13, 8

    def __init__(self):
        super().__init__()
        self.font5 = load_font()
        self.op, self.t0, self.strip = None, 0.0, []
        self.setMinimumSize(160, 64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.dim = False

    def _strip(self, text):
        cols = []
        if not self.font5:
            return cols
        for ch in str(text)[:64]:
            o = ord(ch)
            g = self.font5[(o if 32 <= o <= 126 else ord("?")) - 32]
            for x in range(5):
                col = 0
                for r in range(7):
                    if g[r] & (0x80 >> x):
                        col |= 1 << r
                cols.append(col)
        return cols

    def set_op(self, m):
        self.op = dict(m) if m else None
        self.t0 = time.monotonic()
        op = (self.op or {}).get("op")
        if op in ("matrix_text", "matrix_flash"):
            self.strip = self._strip(self.op.get("text", ""))
        self.update()

    def _text_cols(self, strip, el, speed_ms):
        visible = len(strip) - 1 if strip else 0
        if visible <= self.COLS:
            offset = -((self.COLS - visible) // 2)
        else:
            step = max(40, min(300, int(speed_ms or 90))) / 1000
            offset = -self.COLS + int(el / step) % (len(strip) + self.COLS)
        return [strip[offset + x] if 0 <= offset + x < len(strip) else 0 for x in range(self.COLS)]

    def _flash(self, strip, el, times, interval_ms):
        interval = max(150, min(1000, int(interval_ms or 400))) / 1000
        toggles = 2 * max(1, min(10, int(times or 3)))
        n = int(el / interval)
        on = n >= toggles or n % 2 == 0
        return self._text_cols(strip, el, 90) if on else [0] * self.COLS

    def columns(self):
        """13 column bytes (bit r = row r) for right now."""
        m = self.op or {}
        el = time.monotonic() - self.t0
        op = m.get("op")
        if op == "matrix_text":
            return self._text_cols(self.strip, el, m.get("speed_ms"))
        if op == "matrix_flash":
            return self._flash(self.strip, el, m.get("times"), m.get("interval_ms"))
        if op == "countdown":
            secs = max(1, min(60, int(m.get("seconds") or 1)))
            k = int(el)
            if k < secs:
                return self._text_cols(self._strip(str(secs - k)), el, 90)
            return self._flash(self._strip(m.get("end_text") or "GO"), el - secs, 3, 300)
        return [0] * self.COLS

    def animating(self):
        m = self.op or {}
        op, el = m.get("op"), time.monotonic() - self.t0
        if op == "matrix_text":
            return len(self.strip) - 1 > self.COLS
        if op == "matrix_flash":
            return True
        if op == "countdown":
            return el < int(m.get("seconds") or 1) + 3
        return False

    def caption(self):
        m = self.op
        if m is None:
            return "Waiting for the board to report its display…"
        op, text = m.get("op"), m.get("text", "")
        if op == "matrix_text":
            return f"{'Scrolling' if len(self.strip) - 1 > self.COLS else 'Showing'} “{text}”"
        if op == "matrix_flash":
            return f"Flashing “{text}” {m.get('times', '')}×"
        if op == "countdown":
            return f"Counting down from {m.get('seconds')} to “{m.get('end_text') or 'GO'}”"
        return "Blank (all LEDs off)"

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        cell = min((w - 24) / self.COLS, (h - 24) / self.ROWS)
        gw, gh = cell * self.COLS, cell * self.ROWS
        x0, y0 = (w - gw) / 2, (h - gh) / 2
        p.setPen(QColor(BORDER))
        p.setBrush(QColor("#0b1220"))
        p.drawRoundedRect(QRectF(x0 - 10, y0 - 10, gw + 20, gh + 20), 12, 12)
        cols = self.columns()
        on = QColor(LED_ON if not self.dim else "#335066")
        glow = QColor(on)
        glow.setAlpha(70)
        off = QColor(LED_OFF)
        p.setPen(Qt.PenStyle.NoPen)
        r = cell * 0.34
        for x in range(self.COLS):
            for y in range(self.ROWS):
                c = QPointF(x0 + (x + 0.5) * cell, y0 + (y + 0.5) * cell)
                if (cols[x] >> y) & 1:
                    p.setBrush(QBrush(glow))
                    p.drawEllipse(c, r * 1.6, r * 1.6)
                    p.setBrush(QBrush(on))
                else:
                    p.setBrush(QBrush(off))
                p.drawEllipse(c, r, r)
        p.end()


# ---------------- small widgets ----------------

def section(emoji, title, colour, subtitle):
    """A coloured section heading with a one-line explanation under it."""
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(2, 0, 2, 2)
    v.setSpacing(0)
    t = QLabel(f"{emoji}  {title}")
    t.setStyleSheet(f"color:{colour}; font-size:20px; font-weight:800; letter-spacing:0.5px;")
    s = QLabel(subtitle)
    s.setStyleSheet(f"color:{MUTED}; font-size:12px;")
    s.setWordWrap(True)
    bar = QFrame()
    bar.setFixedHeight(3)
    bar.setStyleSheet(f"background:{colour}; border-radius:1px;")
    v.addWidget(t)
    v.addWidget(s)
    v.addSpacing(3)
    v.addWidget(bar)
    return w


def card_frame():
    f = QFrame()
    f.setObjectName("card")
    return f


class StatusCard(QFrame):
    """One of the four lights at the top: an icon, what it is, its state in colour."""

    def __init__(self, emoji, title, what):
        super().__init__()
        self.setObjectName("status")
        self.setMinimumHeight(64)
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 7, 12, 7)
        icon = QLabel(emoji)
        icon.setStyleSheet("font-size:28px;")
        h.addWidget(icon)
        v = QVBoxLayout()
        v.setSpacing(2)
        self.title = QLabel(title)
        self.title.setStyleSheet(f"color:{TEXT}; font-size:15px; font-weight:700;")
        self.state = QLabel("…")
        self.state.setStyleSheet(f"font-size:17px; font-weight:800; color:{GREY};")
        self.detail = QLabel(what)
        self.detail.setStyleSheet(f"color:{MUTED}; font-size:11px;")
        self.detail.setWordWrap(False)          # one line keeps the cards short; full text in the tooltip
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(7)
        self.bar.hide()
        for x in (self.title, self.state, self.detail, self.bar):
            v.addWidget(x)
        h.addLayout(v, 1)
        self.colour = GREY
        self.set("waiting…", GREY)

    def set(self, state, colour, detail=None, progress=None, badge=None):
        self.colour = colour
        b = (f' <span style="background:{badge[1]}; color:white; font-size:11px; font-weight:700;">'
             f"&nbsp;{esc(badge[0])}&nbsp;</span>") if badge else ""
        self.state.setText(f'<span style="color:{colour}">●</span> {esc(state)}{b}')
        self.state.setStyleSheet(f"font-size:17px; font-weight:800; color:{colour};")
        if detail is not None:
            self.detail.setText(detail if len(detail) <= 48 else detail[:46] + "…")
            self.detail.setToolTip(detail)
        self.setStyleSheet(f"QFrame#status {{ background:{CARD}; border:1px solid {BORDER};"
                           f" border-left:6px solid {colour}; border-radius:12px; }}")
        if progress is None:
            self.bar.hide()
        else:
            self.bar.show()
            self.bar.setValue(int(progress))
            self.bar.setStyleSheet(f"QProgressBar {{ background:{CARD2}; border:none; border-radius:3px; }}"
                                   f" QProgressBar::chunk {{ background:{colour}; border-radius:3px; }}")


class MicBox(QComboBox):
    """Microphone picker; re-scans the devices each time it's opened (Bluetooth comes and goes)."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.setToolTip("Which microphone to use (re-scanned when opened). Default: the MacBook's own mic")
        self.setMinimumWidth(190)
        self.fill()
        self.currentIndexChanged.connect(self.changed)

    def fill(self):
        try:
            from voice import mics, pick_mic
            found = mics()
            best = pick_mic()
        except Exception as e:                  # noqa: BLE001 - no sounddevice / no mics
            found, best = [], None
            self.setToolTip(f"no microphones: {e}")
        want = self.window.mic
        self.blockSignals(True)
        self.clear()
        self.addItem("🎙 MacBook mic (default)", None)
        for i, name in found:
            self.addItem(name + ("  ✓" if i == best else ""), name)
        idx = self.findData(want) if want else 0
        self.setCurrentIndex(max(idx, 0))
        self.blockSignals(False)

    def showPopup(self):
        v = self.window.voice
        if v is None or not v.recording:        # never re-scan under an open stream
            self.fill()
        super().showPopup()

    def changed(self):
        self.window.mic = self.currentData()
        if self.window.voice is not None:
            self.window.voice.mic = self.window.mic
        self.window.log_line(f"[microphone: {self.currentData() or 'default (MacBook mic)'}]")


# ---------------- skills ----------------

def board_skills():
    """The board's own skills, from this repo's copy of the agent (what deploy.sh puts on the board)."""
    sys.path.insert(0, os.path.join(REPO, "board", "llmagent", "python"))
    try:
        from agent.catalog import local_skills
    except Exception:                           # noqa: BLE001 - the panel just shows robot skills
        return {}
    out = {}
    for name, sk in local_skills().items():
        args = {}
        for an, a in sk.args.items():
            spec = {"type": {"str": "text", "int": "int", "float": "number"}.get(a.type, a.type), "desc": a.desc}
            if a.choices:
                spec = {"type": "enum", "values": list(a.choices), "desc": a.desc}
            if a.min is not None:
                spec["min"] = a.min
            if a.max is not None:
                spec["max"] = a.max
            if a.max_len:
                spec["max_len"] = a.max_len
            if not a.required:
                spec["default"] = a.default
            args[an] = spec
        out[name] = {"name": name, "description": sk.desc, "args": args}
    return out


def describe_args(args):
    rows = []
    for an, a in (args or {}).items():
        t = a.get("type")
        if t == "enum":
            what = "one of " + " / ".join(str(v) for v in a.get("values", []))
        elif t in ("int", "number"):
            lo, hi = a.get("min"), a.get("max")
            what = ("whole number" if t == "int" else "number") + (f" {lo:g}–{hi:g}" if lo is not None and hi is not None else "")
        elif t == "text":
            what = "text" + (f" (up to {a['max_len']} characters)" if a.get("max_len") else "")
        else:
            what = str(t)
        req = "optional" if "default" in a else f'<b style="color:{AMBER}">required</b>'
        dflt = f", default <b>{esc(a['default'])}</b>" if a.get("default") not in (None, "") else ""
        note = f'<br><span style="color:{MUTED}">{esc(a["desc"])}</span>' if a.get("desc") else ""
        rows.append(f'<li><span style="color:{CYAN}">{esc(an)}</span>: {esc(what)} ({req}{dflt}){note}</li>')
    return "<ul>" + "".join(rows) + "</ul>" if rows else f'<p style="color:{MUTED}">No settings: just ask for it.</p>'


HOW_TO_ASK = {
    "stand": "stand up", "sit": "sit down", "wave": "wave leg 1 three times",
    "walk": "walk 3 steps toward leg 1", "matrix_text": 'type "Hi" on the matrix',
    "matrix_flash": 'flash "GO" 3 times', "countdown": "count down from 10",
    "matrix_clear": "clear the matrix", "mqtt_reply": 'reply "done"', "wait": "… wait 3 seconds, then …",
    "board_info": "what's your IP address? send it to me", "weather": "what's the weather in Boston?",
    "robot_imu": "what's the robot's tilt?", "get_status": "send me your status",
    "stop": 'just say or type "stop" (it skips the AI)',
}


class SkillsPanel(QWidget):
    """Every skill the agent can plan with: the robot's (live from robot/skills) and the board's."""

    def __init__(self):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(section("🧰", "Skills", PURPLE, "What the robot and board can do. Click one."))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(14)
        self.tree.itemSelectionChanged.connect(self.show_selected)
        v.addWidget(self.tree, 1)
        self.detail = QTextBrowser()
        self.detail.setHtml(f'<p style="color:{MUTED}">👆 Click a skill to see what it does and how to ask for it.</p>')
        v.addWidget(self.detail, 1)
        self.robot_group = QTreeWidgetItem(["🦿 Robot"])
        self.board_group = QTreeWidgetItem(["🧠 Board"])
        for g, colour in ((self.robot_group, ORANGE), (self.board_group, BLUE)):
            f = g.font(0)
            f.setBold(True)
            f.setPointSize(f.pointSize() + 1)
            g.setFont(0, f)
            g.setForeground(0, QColor(colour))
            g.setFlags(g.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.tree.addTopLevelItem(g)
        self.manifest = None
        self.accepted = None
        self.board_status = ""
        for name, sk in sorted(board_skills().items()):
            it = QTreeWidgetItem(["  " + name])
            it.setData(0, Qt.ItemDataRole.UserRole, ("board", sk))
            self.board_group.addChild(it)
        self.fill_robot()
        self.tree.expandAll()

    def set_manifest(self, d):
        if d != self.manifest:
            self.manifest = d
            self.fill_robot()

    def set_board_view(self, ms):
        acc = ms.get("skills") if isinstance(ms, dict) else None
        st = str(ms.get("status", "")) if isinstance(ms, dict) else ""
        if (acc, st) != (self.accepted, self.board_status):
            self.accepted, self.board_status = acc, st
            self.fill_robot()

    def fill_robot(self):
        sel = self.tree.currentItem()
        key = sel.data(0, Qt.ItemDataRole.UserRole) if sel else None
        self.robot_group.takeChildren()
        skills = (self.manifest or {}).get("skills") if isinstance(self.manifest, dict) else None
        n = 0
        if not isinstance(skills, list) or not skills:
            it = QTreeWidgetItem(["  (waiting for the robot's skill list)"])
            it.setForeground(0, QColor(MUTED))
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.robot_group.addChild(it)
        else:
            for sk in skills:
                if not isinstance(sk, dict):
                    continue
                name = str(sk.get("name"))
                label = "  " + name
                if sk.get("motion") is False:
                    label += "  (status only)"
                elif self.accepted is not None and name not in self.accepted:
                    label += "  ⚠ not accepted"
                else:
                    n += 1
                it = QTreeWidgetItem([label])
                if sk.get("motion") is False:
                    it.setForeground(0, QColor(MUTED))
                elif "⚠" in label:
                    it.setForeground(0, QColor(RED))
                it.setData(0, Qt.ItemDataRole.UserRole, ("robot", sk))
                self.robot_group.addChild(it)
                if key and key[0] == "robot" and key[1].get("name") == name:
                    self.tree.setCurrentItem(it)
        self.robot_group.setText(0, f"🦿 Robot  ({n} moves)")
        self.board_group.setText(0, f"🧠 Board  ({self.board_group.childCount()})")
        self.robot_group.setExpanded(True)

    def show_selected(self):
        it = self.tree.currentItem()
        data = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        if not data:
            return
        where, sk = data
        name = sk.get("name")
        colour = ORANGE if where == "robot" else BLUE
        parts = [f'<h2 style="color:{colour}">{esc(name)}</h2>',
                 f'<p style="font-size:14px">{esc(sk.get("description") or "(no description)")}</p>']
        if where == "robot":
            if sk.get("motion") is False:
                parts.append(f'<p style="color:{MUTED}">Status only: the board reads this itself and '
                             "doesn't offer it to the AI.</p>")
            elif self.accepted is not None and name not in self.accepted:
                parts.append(f'<p style="color:{RED}">⚠ The board did not accept this skill, so the AI '
                             f"can't use it. Board says: {esc(self.board_status or '?')}</p>")
            else:
                parts.append(f'<p style="color:{GREEN}">✔ Runs on the robot. The AI can use it.</p>')
        else:
            parts.append(f'<p style="color:{GREEN}">✔ Runs on the UNO Q board itself.</p>')
        parts.append(f'<p style="color:{TEXT}"><b>Settings</b></p>' + describe_args(sk.get("args")))
        if sk.get("max_duration_s"):
            parts.append(f'<p style="color:{MUTED}">Takes at most {esc(sk["max_duration_s"])} s.</p>')
        if name in HOW_TO_ASK:
            parts.append(f'<p style="background:{CARD2}; padding:6px">💬 <b>Try saying:</b> '
                         f'<i style="color:{CYAN}">{esc(HOW_TO_ASK[name])}</i></p>')
        self.detail.setHtml("".join(parts))


# ---------------- the window ----------------

class Window(QMainWindow):
    transcribed = pyqtSignal(str, float)
    voice_error = pyqtSignal(str)

    def __init__(self, mic=None):
        super().__init__()
        self.setWindowTitle(f"Rocky Control Center  ·  {BASE}")
        self.fit_to_screen()
        self.mic = mic
        self.voice = None
        self.bus = Bus()
        self.bus.message.connect(self.on_message)
        self.bus.connected.connect(self.on_connected)
        self.transcribed.connect(self.on_transcribed)
        self.voice_error.connect(lambda e: (self.chat_note(e, RED), self.set_mic_idle()))

        self.broker_up = None
        self.board_seen, self.board_offline = 0.0, False
        self.status = {}
        self.model_t0, self.model_kind = None, None
        self.last_job = self.last_state = self.last_cmd = None
        self.first_status = True
        self.stage, self.job_t0, self.stage_failed = None, None, False
        self.reached = set()
        self.steps, self.step_info, self.cur_step = [], [], 0
        self.skill_by_id = {}
        self.robot_hb, self.robot_hb_t, self.robot_key = None, 0.0, None
        self.manifest_seen = None
        self.matrix_n = None
        self.sent_at = None
        self.pulse = False

        self.build()
        self.timer = QTimer(self, interval=250, timeout=self.tick)
        self.timer.start()
        self.anim = QTimer(self, interval=45, timeout=self.animate)
        self.anim.start()
        self.bus.start()
        QTimer.singleShot(0, self.fit_log)
        self.chat_note("👋 Welcome! Type a command in the box at the bottom (or turn on 🎙 Voice and press 🎤 Speak).\n"
                       "The four cards at the top show whether everything is connected. Click ❓ Help for more.", CYAN)

    # ---------------- layout ----------------

    def fit_to_screen(self):
        """Open as big as the screen allows (a 13" MacBook has ~818 px of usable height)."""
        scr = QApplication.primaryScreen()
        if scr is None:
            self.resize(1500, 950)
            return
        a = scr.availableGeometry()
        w, h = min(1560, int(a.width() * 0.97)), min(1000, a.height() - 30)   # 30: the title bar
        self.resize(w, h)
        self.move(a.x() + (a.width() - w) // 2, a.y())

    def build(self):
        scroll = QScrollArea()                  # last resort on very small screens: scroll, never clip
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.setCentralWidget(scroll)
        root = QWidget()
        root.setObjectName("root")
        scroll.setWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(14, 8, 14, 6)
        outer.setSpacing(8)

        # title row
        top = QHBoxLayout()
        tv = QVBoxLayout()
        tv.setSpacing(0)
        title = QLabel("🤖  Rocky Control Center")
        title.setStyleSheet(f"color:{TEXT}; font-size:25px; font-weight:900;")
        sub = QLabel("Tell the robot what to do by typing or speaking. An AI on the Arduino UNO Q plans it, "
                     "and the Raspberry Pi moves the legs.")
        sub.setStyleSheet(f"color:{MUTED}; font-size:13px;")
        tv.addWidget(title)
        tv.addWidget(sub)
        top.addLayout(tv, 1)
        self.btn_help = self.button("❓ Help", CARD2, TEXT, 15, tip="How this window works")
        self.btn_help.clicked.connect(lambda: QMessageBox.information(self, "How it works", HELP))
        self.btn_resume = self.button("▶  Resume", GREEN, "white", 16,
                                      tip='Unlock the robot after an emergency stop (sends "resume")')
        self.btn_resume.clicked.connect(lambda: self.send("resume"))
        self.btn_estop = self.button("🛑  STOP ROBOT", RED, "white", 18, tip="Emergency stop: goes straight to "
                                     "the robot (no AI) and cancels the board's plan. Shortcut: Ctrl+.")
        self.btn_estop.setMinimumHeight(46)
        for b in (self.btn_help, self.btn_resume, self.btn_estop):
            top.addWidget(b)
        outer.addLayout(top)

        # status cards
        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.card_mqtt = StatusCard("📡", "Internet link (MQTT)", f"the message server ({HOST})")
        self.card_board = StatusCard("🧠", "UNO Q board", "runs the AI and the safety checks")
        self.card_model = StatusCard("✨", "AI model", "turns your words into a plan")
        self.card_robot = StatusCard("🦿", "Robot (rocky)", "the Raspberry Pi that moves the legs")
        for c in (self.card_mqtt, self.card_board, self.card_model, self.card_robot):
            cards.addWidget(c, 1)
        outer.addLayout(cards)

        # main area: chat | doing + matrix | skills
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setHandleWidth(10)

        chat_col = QWidget()
        cv = QVBoxLayout(chat_col)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.addWidget(section("💬", "Chat", BLUE, "Your commands, and what the board says back."))
        self.chat = QTextBrowser()
        self.chat.setOpenExternalLinks(False)
        cv.addWidget(self.chat, 1)
        split.addWidget(chat_col)

        mid = QWidget()
        mv = QVBoxLayout(mid)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.addWidget(section("⚙️", "What it's doing", ORANGE, "Live progress of the current command, step by step."))
        doing = card_frame()
        dv = QVBoxLayout(doing)
        dv.setContentsMargins(12, 12, 12, 12)
        stages = QHBoxLayout()
        stages.setSpacing(4)
        self.stage_lbls = {}
        for i, (key, emoji, label, tip) in enumerate(STAGES):
            lbl = QLabel(f"{emoji}\n{label}")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setToolTip(tip)
            lbl.setMinimumWidth(74)
            self.stage_lbls[key] = lbl
            stages.addWidget(lbl, 1)
            if i < len(STAGES) - 1:
                a = QLabel("›")
                a.setStyleSheet(f"color:{MUTED}; font-size:20px;")
                stages.addWidget(a)
        dv.addLayout(stages)
        self.lbl_now = QLabel("Waiting for a command.")
        self.lbl_now.setWordWrap(True)
        self.lbl_now.setStyleSheet(f"color:{TEXT}; font-size:17px; font-weight:600; padding-top:8px;")
        dv.addWidget(self.lbl_now)
        self.lbl_cmd = QLabel("")
        self.lbl_cmd.setWordWrap(True)
        self.lbl_cmd.setStyleSheet(f"color:{MUTED}; font-size:12px;")
        dv.addWidget(self.lbl_cmd)
        pl = QLabel("PLAN")
        pl.setStyleSheet(f"color:{ORANGE}; font-size:12px; font-weight:800; padding-top:6px;")
        dv.addWidget(pl)
        self.plan_box = QWidget()
        self.plan_grid = QGridLayout(self.plan_box)
        self.plan_grid.setContentsMargins(0, 0, 0, 0)
        self.plan_grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.plan_grid.setColumnStretch(3, 1)
        self.plan_grid.setVerticalSpacing(1)
        plan_scroll = QScrollArea()             # long plans scroll instead of making the window taller
        plan_scroll.setWidgetResizable(True)
        plan_scroll.setFrameShape(QFrame.Shape.NoFrame)
        plan_scroll.setMinimumHeight(30)
        plan_scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background:transparent; }")
        plan_scroll.setWidget(self.plan_box)
        dv.addWidget(plan_scroll, 1)
        self.lbl_result = QLabel("")
        self.lbl_result.setMaximumHeight(40)
        self.lbl_result.setWordWrap(True)
        self.lbl_result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        dv.addWidget(self.lbl_result)
        self.lbl_cmd.hide()
        self.lbl_result.hide()
        mid_split = QSplitter(Qt.Orientation.Vertical)
        mid_split.setHandleWidth(8)
        mid_split.setChildrenCollapsible(False)
        mid_split.addWidget(doing)
        mat_box = QWidget()
        matv = QVBoxLayout(mat_box)
        matv.setContentsMargins(0, 0, 0, 0)
        matv.addWidget(section("🔲", "LED matrix", CYAN, "A live copy of what the board's 8×13 LED display shows."))
        mcard = card_frame()
        mcv = QVBoxLayout(mcard)
        mcv.setContentsMargins(10, 10, 10, 8)
        self.matrix = MatrixView()
        mcv.addWidget(self.matrix, 1)
        self.lbl_matrix = QLabel(self.matrix.caption())
        self.lbl_matrix.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_matrix.setStyleSheet(f"color:{CYAN}; font-size:13px;")
        mcv.addWidget(self.lbl_matrix)
        matv.addWidget(mcard, 1)
        mid_split.addWidget(mat_box)
        mid_split.setStretchFactor(0, 5)       # drag the divider to trade plan space for matrix space
        mid_split.setStretchFactor(1, 4)
        mv.addWidget(mid_split, 1)
        split.addWidget(mid)

        self.skills = SkillsPanel()
        split.addWidget(self.skills)
        split.setSizes([560, 560, 400])
        upper = QWidget()
        uv = QVBoxLayout(upper)
        uv.setContentsMargins(0, 0, 0, 0)
        uv.setSpacing(10)
        uv.addWidget(split, 1)

        # input bar
        bar = card_frame()
        bar.setObjectName("inputbar")
        bh = QHBoxLayout(bar)
        bh.setContentsMargins(12, 10, 12, 10)
        bh.setSpacing(10)
        self.input = QLineEdit()
        self.input.setPlaceholderText('Tell the robot what to do…   e.g. "stand up, wait 3 seconds, then sit down"')
        self.input.setMinimumHeight(48)
        self.input.returnPressed.connect(self.send_typed)
        self.btn_send = self.button("Send  ➤", BLUE, "white", 18, tip="Send the command (Enter)")
        self.btn_send.setMinimumHeight(48)
        self.btn_send.clicked.connect(self.send_typed)
        self.btn_voice = QPushButton("🎙  Voice: off")
        self.btn_voice.setCheckable(True)
        self.btn_voice.setMinimumHeight(48)
        self.btn_voice.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_voice.setToolTip("Turn on speech recognition (runs offline on this computer)")
        self.btn_voice.toggled.connect(self.toggle_voice)
        self.style_voice(False)
        self.btn_mic = self.button("🎤  Speak", PINK, "white", 18,
                                   tip="Click, say your command, click again to send (or Ctrl+Space)")
        self.btn_mic.setMinimumHeight(48)
        self.btn_mic.setEnabled(False)
        self.btn_mic.clicked.connect(self.mic_clicked)
        vcol = QVBoxLayout()
        vcol.setSpacing(4)
        self.mic_box = MicBox(self)
        self.chk_autosend = QCheckBox("send what I say right away")
        self.chk_autosend.setChecked(True)
        self.chk_autosend.setToolTip("Off: put what was heard in the text box so you can fix it first")
        vcol.addWidget(self.mic_box)
        vcol.addWidget(self.chk_autosend)
        bh.addWidget(self.input, 1)
        bh.addWidget(self.btn_send)
        bh.addWidget(self.btn_voice)
        bh.addWidget(self.btn_mic)
        bh.addLayout(vcol)
        uv.addWidget(bar)
        QShortcut(QKeySequence("Ctrl+Space"), self, activated=self.mic_clicked)
        QShortcut(QKeySequence("Ctrl+."), self, activated=lambda: self.estop("Ctrl+."))

        # log (small, collapsible, drag the divider to resize)
        self.log_box = QWidget()
        lv = QVBoxLayout(self.log_box)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(2)
        lh = QHBoxLayout()
        self.btn_log = QPushButton("📜 Log ▾")
        self.btn_log.setCheckable(True)
        self.btn_log.setChecked(True)
        self.btn_log.setFlat(True)
        self.btn_log.setStyleSheet(f"color:{MUTED}; font-weight:700; text-align:left; border:none;")
        self.btn_log.toggled.connect(self.toggle_log)
        lh.addWidget(self.btn_log)
        hint = QLabel("raw MQTT messages, for debugging")
        hint.setStyleSheet(f"color:{GREY}; font-size:11px;")
        lh.addWidget(hint)
        lh.addStretch()
        self.chk_noisy = QCheckBox("show heartbeats")
        self.chk_noisy.setStyleSheet(f"color:{MUTED}; font-size:11px;")
        lh.addWidget(self.chk_noisy)
        clear = QPushButton("clear")
        clear.setFlat(True)
        clear.setStyleSheet(f"color:{MUTED}; font-size:11px; border:none;")
        lh.addWidget(clear)
        lv.addLayout(lh)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(3000)
        self.log.setFont(QFont("Menlo", 10))
        self.log.setMinimumHeight(40)
        clear.clicked.connect(self.log.clear)
        lv.addWidget(self.log, 1)
        self.vsplit = QSplitter(Qt.Orientation.Vertical)
        self.vsplit.setHandleWidth(8)
        self.vsplit.setChildrenCollapsible(False)
        self.vsplit.addWidget(upper)
        self.vsplit.addWidget(self.log_box)
        self.vsplit.setStretchFactor(0, 1)
        self.vsplit.setStretchFactor(1, 0)
        self.vsplit.setSizes([10000, 110])
        outer.addWidget(self.vsplit, 1)

        self.paint_stages()
        self.paint_plan()
        self.input.setFocus()

    def button(self, text, bg, fg, size, tip=""):
        b = QPushButton(text)
        b.setToolTip(tip)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setStyleSheet(self.button_css(bg, fg, size))
        return b

    @staticmethod
    def button_css(bg, fg, size):
        return (f"QPushButton {{ background:{bg}; color:{fg}; font-size:{size}px; font-weight:800;"
                f" border:none; border-radius:12px; padding:10px 20px; }}"
                f" QPushButton:hover {{ background:{QColor(bg).lighter(118).name()}; }}"
                f" QPushButton:pressed {{ background:{QColor(bg).darker(120).name()}; }}"
                f" QPushButton:disabled {{ background:{CARD2}; color:{GREY}; }}")

    def style_voice(self, on):
        self.btn_voice.setText("🎙  Voice: ON" if on else "🎙  Voice: off")
        self.btn_voice.setStyleSheet(self.button_css(PURPLE if on else CARD2, "white" if on else MUTED, 16))

    def fit_log(self):
        """Start with the log folded away if this screen is too short to show everything with it."""
        root = self.centralWidget().widget()
        if root.minimumSizeHint().height() > self.centralWidget().viewport().height():
            self.btn_log.setChecked(False)

    def toggle_log(self, show):
        """Collapsing hands the log's space back to the chat; expanding takes ~110 px again."""
        self.log.setVisible(show)
        head = self.btn_log.sizeHint().height() + 4
        if show:
            self.log_box.setMaximumHeight(16777215)
            total = sum(self.vsplit.sizes())
            self.vsplit.setSizes([total - 110, 110])
        else:
            self.log_box.setMaximumHeight(head)
            total = sum(self.vsplit.sizes())
            self.vsplit.setSizes([total - head, head])
        self.btn_log.setText("📜 Log ▾" if show else "📜 Log ▸")

    # ---------------- chat / log output ----------------

    def _bubble(self, html, bg, align):
        self.chat.append(f'<table width="82%" align="{align}" cellpadding="10" cellspacing="0" bgcolor="{bg}">'
                         f"<tr><td>{html}</td></tr></table>")
        self.chat.moveCursor(QTextCursor.MoveOperation.End)

    def chat_add(self, who, colour, text, extra=""):
        t = time.strftime("%H:%M")
        if who == "you":
            self._bubble(f'<span style="color:#dbeafe; font-size:11px">🧑 you · {t}</span><br>'
                         f'<span style="color:white; font-size:15px">{esc(text)}</span>', "#2563eb", "right")
            return
        bg = {"done": "#14532d", "failed": "#7f1d1d", "ESTOP": "#991b1b"}.get(who, CARD2)
        icon = {"done": "✅", "failed": "❌", "ESTOP": "🛑", "board": "🤖"}.get(who, "•")
        label = {"done": "Done", "failed": "Didn't work", "ESTOP": "Emergency stop", "board": "board"}.get(who, who)
        self._bubble(f'<span style="color:{colour}; font-size:12px; font-weight:700">{icon} {label}</span>'
                     f'<span style="color:{MUTED}; font-size:11px"> · {t}</span><br>'
                     f'<span style="color:{TEXT}; font-size:14px">{esc(text)}</span>'
                     f'<span style="color:{MUTED}; font-size:11px">{esc(extra)}</span>', bg, "left")

    def chat_note(self, text, colour=MUTED):
        html = esc(text).replace("\n", "<br>")
        self.chat.append(f'<p align="center" style="color:{colour}; font-size:12px">{html}</p>')
        self.chat.moveCursor(QTextCursor.MoveOperation.End)

    def log_line(self, text):
        self.log.appendPlainText(f"{time.strftime('%H:%M:%S')} {text}")

    def since(self):
        return f"  (+{time.perf_counter() - self.sent_at:.1f} s)" if self.sent_at else ""

    # ---------------- sending ----------------

    def send_typed(self):
        text = self.input.text().strip()
        if text:
            self.input.clear()
            self.send(text)

    def send(self, text):
        for t in TOPIC_IN_TEXT.findall(text):
            if self.bus.watch(t.rstrip("/.,")):
                self.log_line(f"[now also watching {t.rstrip('/.,')}]")
        self.sent_at = time.perf_counter()
        self.bus.publish(CMD, text)
        self.chat_add("you", BLUE, text)
        self.log_line(f">> {CMD}  {text}")
        if self.broker_up is False:
            self.chat_note("⚠ Not connected to the MQTT broker: the command will go out once it reconnects.", AMBER)
        m = (self.status.get("model") or {}).get("status", "")
        if self.status and not str(m).startswith("ready") and not text.startswith("/") \
                and text.lower() not in ("stop", "resume"):
            self.chat_note("⏳ The AI model isn't ready yet, so this command may wait or be refused. "
                           "Watch the ✨ AI model card.", AMBER)

    def estop(self, why):
        self.bus.publish(ESTOP, f"gui estop ({why})")
        self.bus.publish(CMD, "stop")
        self.chat_add("ESTOP", "#fecaca", "Stop sent straight to the robot, and the board's plan was cancelled.",
                      '  Press ▶ Resume (or say "resume") to unlock it.')
        self.log_line(f">> {ESTOP}  ({why})")

    # ---------------- voice ----------------

    def toggle_voice(self, on):
        self.style_voice(on)
        if on and self.voice is None:
            try:
                from voice import Voice
            except ImportError as e:
                self.chat_note(f"Voice needs faster-whisper and sounddevice in the venv ({e})", RED)
                self.btn_voice.setChecked(False)
                return
            self.voice = Voice(mic=self.mic)
            self.voice.load_async()
            self.chat_note("🎙 Loading the speech model (a few seconds)…", PURPLE)

            def wait_loaded():
                self.voice.ready.wait()
                if self.voice.error:
                    self.voice_error.emit(f"Speech model failed to load: {self.voice.error}")
                else:
                    self.transcribed.emit("\x00ready", 0.0)
            threading.Thread(target=wait_loaded, daemon=True).start()
        if not on and self.voice is not None and self.voice.recording:
            self.voice.stop()
        self.set_mic_idle()

    def voice_ok(self):
        return (self.btn_voice.isChecked() and self.voice is not None and self.voice.ready.is_set()
                and not self.voice.error)

    def set_mic_idle(self):
        loading = self.btn_voice.isChecked() and self.voice is not None and not self.voice.ready.is_set()
        self.btn_mic.setText("🎤  loading…" if loading else "🎤  Speak")
        self.btn_mic.setStyleSheet(self.button_css(PINK, "white", 18))
        self.btn_mic.setEnabled(self.voice_ok())

    def mic_clicked(self):
        if not self.btn_mic.isEnabled() or self.voice is None:
            return
        if not self.voice.recording:
            try:
                name = self.voice.start()
            except Exception as e:                  # noqa: BLE001 - no mic / permission denied
                self.chat_note(f"Could not open the microphone: {e}", RED)
                return
            self.btn_mic.setText("⏺  Listening… click to send")
            self.btn_mic.setStyleSheet(self.button_css(RED, "white", 16))
            self.log_line(f"[listening on {name}]")
            return
        self.btn_mic.setText("…  transcribing")
        self.btn_mic.setStyleSheet(self.button_css(AMBER, "white", 16))
        self.btn_mic.setEnabled(False)

        def work():
            try:
                text, secs, took = self.voice.stop()
                self.transcribed.emit(text, took)
            except Exception as e:                  # noqa: BLE001
                self.voice_error.emit(str(e))
        threading.Thread(target=work, daemon=True).start()

    def on_transcribed(self, text, took):
        if text == "\x00ready":
            self.chat_note("🎙 Speech ready: press 🎤 Speak (or Ctrl+Space), talk, then press it again.", PURPLE)
            self.set_mic_idle()
            return
        self.set_mic_idle()
        if not text:
            self.chat_note("🎙 Didn't catch anything. Try again a little closer to the mic.", AMBER)
            return
        self.chat_note(f"🎙 heard: “{text}”  ({took:.1f} s)", PINK)
        if SPOKEN_STOP.match(re.sub(r"[^a-z ]", "", text.lower()).strip()):
            self.estop("voice")
        elif self.chk_autosend.isChecked():
            self.send(text)
        else:
            self.input.setText(text)
            self.input.setFocus()

    # ---------------- incoming ----------------

    def on_connected(self, up):
        self.broker_up = up
        self.log_line(f"[{'connected to' if up else 'disconnected from'} {HOST}:{PORT}]")
        self.paint_cards()

    def on_message(self, topic, text, retained):
        if topic.startswith(ROBOT):
            sub = topic[len(ROBOT):]
            if sub not in NOISY or self.chk_noisy.isChecked():
                self.log_line(f"{'(retained) ' if retained else ''}{topic}  {text[:300]}")
            self.on_robot(sub, text, retained)
        elif topic == STATUS:
            self.log_status(text, retained)
            self.on_status(text, retained)
        else:
            self.log_line(f"{'(retained) ' if retained else ''}{topic}  {text[:300]}")
            if not retained:
                where = "" if topic == CMD else f"[{topic}] "
                self.chat_add("board", GREEN, where + text, self.since())

    def log_status(self, text, retained):
        try:
            s = json.loads(text)
        except ValueError:
            self.log_line(f"{STATUS}  {text[:200]}")
            return
        bits = [f"state={s.get('state')}"]
        if s.get("plan"):
            bits.append(f"plan={s['plan'].get('steps')} step={s['plan'].get('step')}")
        if (s.get("model") or {}).get("status"):
            bits.append(f"model={s['model']['status']}")
        self.log_line(f"{'(retained) ' if retained else ''}status  " + "  ".join(bits))

    def on_robot(self, sub, text, retained):
        try:
            d = json.loads(text) if text else {}
        except ValueError:
            d = {}
        if sub == "brain_heartbeat":
            if not retained:
                self.board_seen = time.monotonic()
                self.board_offline = False
            return
        if sub == "heartbeat":
            self.robot_hb = d
            self.robot_hb_t = 0.0 if retained else time.monotonic()
            key = (d.get("state"), d.get("latched"), d.get("reason"))
            if key != self.robot_key:
                self.robot_key = key
                self.log_line(f"[robot {d.get('state')}{' LATCHED' if d.get('latched') else ''}"
                              f"{' (' + d['reason'] + ')' if d.get('reason') else ''}]")
            self.paint_cards()
        elif sub == "skills":
            self.skills.set_manifest(d if isinstance(d, dict) else None)
            names = [x.get("name") for x in d.get("skills", [])] if isinstance(d.get("skills"), list) else []
            if names != self.manifest_seen:
                self.manifest_seen = names
                motion = [x["name"] for x in d.get("skills", []) if x.get("motion", True)]
                self.chat_note(f"🦿 The robot can: {', '.join(motion) or 'nothing yet'}", ORANGE)
        elif sub == "skill":
            self.skill_by_id[d.get("id")] = d.get("skill")
            i = self.step_for(d.get("skill"))
            if i is not None:
                args = d.get("args") or {}
                self.step_info[i]["args"] = ", ".join(f"{k}={v}" for k, v in args.items())
                self.step_info[i]["ack"] = "sent to robot"
                self.paint_plan()
        elif sub == "ack":
            i = self.step_for(self.skill_by_id.get(d.get("id")))
            if i is not None:
                st = d.get("state")
                info = self.step_info[i]
                info["ack"] = {"accepted": "accepted", "started": "moving…"}.get(st, st) \
                    + (f" ({d['reason']})" if d.get("reason") else "")
                if st == "done":
                    info["state"] = "done"
                    res = d.get("result") or {}
                    info["ack"] = f"done in {res['duration_s']} s" if res.get("duration_s") is not None else "done"
                    if res.get("moved") is False:
                        info["ack"] += " (dry run)"
                elif st in ("rejected", "error", "stopped"):
                    info["state"] = "failed"
                self.paint_plan()
        elif sub == "estop":
            self.chat_note("🛑 Emergency stop sent to the robot", RED)

    def step_for(self, skill):
        if not skill or not self.steps:
            return None
        i = self.cur_step - 1
        if 0 <= i < len(self.steps) and self.steps[i] == skill:
            return i
        for j, s in enumerate(self.steps):
            if s == skill and self.step_info[j]["state"] in ("pending", "running"):
                return j
        return None

    def on_status(self, text, retained):
        try:
            s = json.loads(text)
        except ValueError:
            return
        if s.get("online") is False:
            self.board_offline = True
            self.matrix.dim = True
            self.matrix.update()
            self.paint_cards()
            return
        if not retained:
            self.board_seen = time.monotonic()
            self.board_offline = False
        self.matrix.dim = False
        self.status = s
        self.track_model(s)
        if "manifest" in s:
            self.skills.set_board_view(s.get("manifest"))
        m = s.get("matrix")
        if isinstance(m, dict) and m.get("n") != self.matrix_n:
            self.matrix_n = m.get("n")
            self.matrix.set_op(m)
            self.lbl_matrix.setText(self.matrix.caption())

        state, result, plan = s.get("state"), s.get("last_result"), s.get("plan")
        if self.first_status:                       # don't replay the last job from the retained status
            self.first_status = False
            self.last_job = (result or {}).get("job")
            self.last_state, self.last_cmd = state, s.get("last_cmd")
            self.paint_cards()
            return
        if s.get("last_cmd") != self.last_cmd and s.get("last_cmd") and not str(s["last_cmd"]).startswith("/"):
            self.last_cmd = s.get("last_cmd")
            if state == "idle" and not plan:
                self.start_job(self.last_cmd)
        if state == "thinking" and self.stage != "thinking":
            if self.stage in (None, "finished"):
                self.start_job(s.get("last_cmd"))
            self.set_stage("thinking")
        if plan and plan.get("steps") is not None and plan.get("steps") != self.steps and self.stage in ("thinking", "sent"):
            self.steps = list(plan["steps"])
            self.step_info = [{"state": "pending", "args": "", "ack": ""} for _ in self.steps]
            self.cur_step = 0
            self.set_stage("planned")
        if plan and isinstance(plan.get("step"), int) and plan["step"] > self.cur_step and self.steps:
            for j in range(min(plan["step"] - 1, len(self.steps))):      # every earlier step is finished
                if self.step_info[j]["state"] in ("pending", "running"):
                    self.step_info[j]["state"] = "done"
            self.cur_step = plan["step"]
            if 0 < self.cur_step <= len(self.steps):
                self.step_info[self.cur_step - 1]["state"] = "running"
            self.set_stage("running")
        if str(state).startswith("executing:"):
            self.lbl_now.setText(f"🦿 Running <b style='color:{ORANGE}'>{esc(state.split(':', 1)[1])}</b>"
                                 f"  ·  step {self.cur_step} of {len(self.steps)}")
        self.paint_plan()
        if result and result.get("job") != self.last_job:
            self.last_job = result.get("job")
            self.finish_job(result)
        self.last_state = state
        self.paint_cards()

    def track_model(self, s):
        """Remember when warming up / re-caching started, for the progress bar."""
        m = str((s.get("model") or {}).get("status", ""))
        if m.startswith("ready") or not m:
            self.model_t0, self.model_kind = None, None
            return
        kind = "recache" if m.startswith("re-caching") else "warmup"
        if self.model_kind != kind:
            self.model_kind = kind
            up = s.get("uptime_s")
            self.model_t0 = (time.monotonic() - up) if (kind == "warmup" and isinstance(up, (int, float))) \
                else time.monotonic()

    def start_job(self, cmd):
        self.stage, self.job_t0 = None, time.monotonic()
        self.reached = set()
        self.steps, self.step_info, self.cur_step = [], [], 0
        self.lbl_cmd.setText(f"“{esc(cmd or '')}”")
        self.lbl_cmd.setVisible(bool(cmd))
        self.lbl_result.setText("")
        self.lbl_result.hide()
        self.set_stage("sent")

    def finish_job(self, r):
        ok = r.get("ok")
        detail = r.get("detail", "")
        if ok:
            for info in self.step_info:
                if info["state"] in ("pending", "running"):
                    info["state"] = "done"
        elif 0 < self.cur_step <= len(self.step_info):
            self.step_info[self.cur_step - 1]["state"] = "failed"
        self.set_stage("finished", failed=not ok)
        secs = r.get("ms", 0) / 1000
        colour = GREEN if ok else RED
        self.lbl_now.setText(f'<span style="color:{colour}">{"✅ Done" if ok else "❌ Didn’t work"}</span>'
                             f'<span style="color:{MUTED}"> in {secs:.1f} s</span>')
        self.lbl_result.setText(f'<span style="color:{colour}">{esc(detail)}</span>')
        self.lbl_result.show()
        self.chat_add("done" if ok else "failed", "#86efac" if ok else "#fca5a5", detail, f"  ({secs:.1f} s)")
        self.paint_plan()

    # ---------------- painting ----------------

    def set_stage(self, stage, failed=False):
        self.stage, self.stage_failed = stage, failed
        self.reached.add(stage)
        self.paint_stages()

    def paint_stages(self):
        cur = STAGE_KEYS.index(self.stage) if self.stage in STAGE_KEYS else -1
        for i, (key, emoji, label, _) in enumerate(STAGES):
            lbl = self.stage_lbls[key]
            if key == "finished":
                failed_here = self.stage_failed and cur == i
                lbl.setText(f"{'❌' if failed_here else emoji}\n{'Failed' if failed_here else label}")
            if i < cur and key in self.reached:
                css = f"background:{GREEN}; color:white;"
            elif i == cur:
                c = RED if (key == "finished" and self.stage_failed) else GREEN if key == "finished" else AMBER
                css = f"background:{c}; color:white;"
            else:
                css = f"background:{CARD2}; color:{GREY};"
            lbl.setStyleSheet(f"QLabel {{ {css} border-radius:10px; padding:6px 4px; font-size:13px; font-weight:700; }}")

    def paint_plan(self):
        while self.plan_grid.count():
            w = self.plan_grid.takeAt(0).widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        if not self.steps:
            msg = ("The plan appears here once the AI has made one." if self.stage in (None, "sent", "thinking")
                   else "No plan was made.")
            lbl = QLabel(msg)
            lbl.setStyleSheet(f"color:{GREY}; font-size:13px;")
            self.plan_grid.addWidget(lbl, 0, 0)
            return
        icon = {"pending": ("○", GREY), "running": ("▶", AMBER), "done": ("✔", GREEN), "failed": ("✖", RED)}
        for i, (skill, info) in enumerate(zip(self.steps, self.step_info)):
            sym, colour = icon[info["state"]]
            cells = [(sym, f"color:{colour}; font-size:16px; font-weight:900;"),
                     (f"{i + 1}. {skill}", f"color:{TEXT}; font-size:14px; font-weight:700;"),
                     (info["args"], f"color:{MUTED}; font-size:12px;"),
                     (info["ack"], f"color:{colour}; font-size:12px; font-weight:600;")]
            for col, (text, css) in enumerate(cells):
                lbl = QLabel(esc(text))
                lbl.setStyleSheet(css)
                self.plan_grid.addWidget(lbl, i, col)

    def paint_cards(self):
        now = time.monotonic()
        # MQTT
        if self.broker_up is None:
            self.card_mqtt.set("Connecting…", AMBER)
        elif self.broker_up:
            self.card_mqtt.set("Connected", GREEN)
        else:
            self.card_mqtt.set("Disconnected", RED, "can't reach the message server: check the Wi-Fi")

        # UNO Q board
        fresh = bool(self.board_seen) and now - self.board_seen < 4
        if not self.broker_up:
            self.card_board.set("Unknown", GREY, "waiting for the internet link")
        elif self.board_offline:
            self.card_board.set("Offline", RED, "the board app isn't running or lost its connection")
        elif fresh:
            busy = self.status.get("state") not in ("", "idle", None)
            self.card_board.set("Busy" if busy else "Online", AMBER if busy else GREEN,
                                "working on a command" if busy else "runs the AI and the safety checks")
        elif self.status:
            self.card_board.set("No signal", RED, "no heartbeat from the board for a few seconds")
        else:
            self.card_board.set("Waiting…", GREY, "no news from the board yet")

        # AI model
        m = self.status.get("model") or {}
        mstat = str(m.get("status", ""))
        name = str(m.get("name", "")).split("/")[-1].replace("-Q4_0", "") or "the model"
        state = str(self.status.get("state", ""))
        if not self.status or self.board_offline:
            self.card_model.set("Unknown", GREY, "waiting for the board")
        elif not fresh:
            self.card_model.set("Unknown", GREY, "the board isn't answering")
        elif "not reachable" in mstat:
            self.card_model.set("Unavailable", RED, "AI not running: only simple keyword commands work")
        elif mstat.startswith("ready"):
            if state == "thinking":
                el = now - self.job_t0 if self.job_t0 else 0
                self.card_model.set(f"Thinking… {el:.0f} s", BLUE if self.pulse else CYAN,
                                    f"{name} is writing a plan")
            elif state.startswith("executing"):
                self.card_model.set("Plan running", CYAN, f"{name} has finished planning")
            else:
                self.card_model.set("Ready", GREEN, f"{name} is warmed up: send a command")
        elif "fail" in mstat:
            self.card_model.set("Problem", RED, mstat[:80])
        else:
            expect = float(m.get("warmup_s") or 115)
            el = now - self.model_t0 if self.model_t0 else 0
            pct = max(3, min(97, 100 * el / expect))
            left = max(0, expect - el)
            what = "Updating" if self.model_kind == "recache" else "Warming up"
            why = ("the robot's skills changed, so it re-reads its instructions" if self.model_kind == "recache"
                   else "loading the model and reading its instructions")
            self.card_model.set(f"{what}… ~{left:.0f} s", AMBER, why, progress=pct)

        # robot
        d = self.robot_hb or {}
        hb_fresh = bool(self.robot_hb_t) and now - self.robot_hb_t < 3.5
        badge = None
        if d.get("dry_run") is True:
            badge = ("DRY RUN", CYAN)
        elif d.get("dry_run") is False:
            badge = ("LIVE MOTORS", RED)
        if not d or d.get("state") == "offline":
            self.card_robot.set("Offline", RED, "the robot's Pi isn't running or isn't connected")
        elif not hb_fresh:
            self.card_robot.set("No signal", RED, f"no heartbeat for a few seconds (last: {d.get('state')})")
        elif d.get("latched"):
            self.card_robot.set("EMERGENCY STOPPED", RED, "press ▶ Resume to unlock it", badge=badge)
        else:
            st = d.get("state")
            if st == "idle":
                self.card_robot.set("Ready", GREEN, f"pose: {d.get('pose') or '?'}", badge=badge)
            elif st in ("executing", "running", "busy"):
                sk = (self.status.get("robot") or {}).get("step") or {}
                self.card_robot.set(f"Moving{': ' + sk['skill'] if sk.get('skill') else ''}", BLUE,
                                    "running a skill", badge=badge)
            elif st == "stopped":
                self.card_robot.set("Stopped", AMBER, f"{d.get('reason') or 'stopped'}: the next command restarts it",
                                    badge=badge)
            else:
                self.card_robot.set(str(st), RED if st == "fault" else AMBER, d.get("reason") or "", badge=badge)

    def tick(self):
        self.pulse = not self.pulse
        if self.stage in ("sent", "thinking", "planned") and self.job_t0:
            el = time.monotonic() - self.job_t0
            base = {"sent": "📥 The board received it…", "thinking": "🧠 The AI is writing a plan…",
                    "planned": "🛡️ Plan passed the safety checks. Checking the robot…"}[self.stage]
            self.lbl_now.setText(f"{base}  <span style='color:{MUTED}'>{el:.1f} s</span>")
        self.paint_cards()

    def animate(self):
        if self.matrix.animating():
            self.matrix.update()

    def closeEvent(self, e):
        if self.voice is not None and self.voice.recording:
            self.voice.stop()
        self.bus.stop()
        super().closeEvent(e)


STYLE = f"""
QMainWindow, QWidget#root, QScrollArea {{ background:{BG}; }}
QWidget {{ color:{TEXT}; font-size:13px; }}
QFrame#card, QFrame#inputbar {{ background:{CARD}; border:1px solid {BORDER}; border-radius:14px; }}
QFrame#inputbar {{ border:2px solid {BLUE}; }}
QTextBrowser, QTreeWidget {{ background:{CARD}; border:1px solid {BORDER}; border-radius:12px; padding:6px; }}
QTreeWidget::item {{ padding:4px 2px; }}
QTreeWidget::item:selected {{ background:{PURPLE}; color:white; border-radius:6px; }}
QPlainTextEdit {{ background:#0b1220; color:{MUTED}; border:1px solid {BORDER}; border-radius:8px; }}
QLineEdit {{ background:{BG}; color:white; font-size:18px; border:2px solid {BORDER}; border-radius:12px;
             padding:6px 14px; }}
QLineEdit:focus {{ border:2px solid {BLUE}; }}
QComboBox {{ background:{CARD2}; border:1px solid {BORDER}; border-radius:8px; padding:4px 8px; }}
QCheckBox {{ color:{MUTED}; }}
QSplitter::handle {{ background:transparent; }}
QToolTip {{ background:{CARD2}; color:{TEXT}; border:1px solid {BORDER}; padding:6px; }}
QScrollBar:vertical {{ background:transparent; width:10px; }}
QScrollBar::handle:vertical {{ background:{BORDER}; border-radius:5px; min-height:30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height:0; }}
"""


def main():
    mic = sys.argv[sys.argv.index("--mic") + 1] if "--mic" in sys.argv else None   # name or number
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    w = Window(mic=mic)
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
