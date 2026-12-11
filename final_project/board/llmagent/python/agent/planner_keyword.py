"""Stage 1 planner: keywords and regular expressions, no model.

Produces the same {"steps": [...]} plan the model will produce in Stage 2/3, so the gate,
validator and executor are identical across stages. It finds each action's keyword in the
command and orders the steps by where they appear, which handles "do A and then B".
Its known weaknesses (typos, reversed order like "reply after you show") are exactly what
the model is meant to fix; the Stage 2 test set measures both.
"""

import re

from . import config as cfg

Q = r'(?:"(?P<{0}d>[^"]*)"|“(?P<{0}c>[^”]*)”|\'(?P<{0}s>[^\']*)\')'


def _quoted(m, name):
    for k in ("d", "c", "s"):
        v = m.group(name + k)
        if v is not None:
            return v
    return None


TEXT_RE = re.compile(
    r"\b(?:type|show|display|write|print|scroll|put)\b\s*(?:the\s+)?(?:(?:text|word|message)\s+)?"
    + "(?:" + Q.format("t") + r"|(?P<tw>[^\s\"'“”]+))", re.I)
FLASH_RE = re.compile(r"\b(?:flash|blink)\b\s*(?:the\s+)?(?:(?:text|word|message)\s+)?"
                      + "(?:" + Q.format("f") + r"|(?P<fw>[^\s\"'“”]+))", re.I)
TIMES_RE = re.compile(r"\b(\d+)\s*(?:times|x)\b", re.I)
CLEAR_RE = re.compile(r"\b(?:clear|blank|erase)\b", re.I)
WAIT_RE = re.compile(r"\b(?:wait|pause|sleep)\s+(?:for\s+)?(?P<n>\d+(?:\.\d+)?)\s*(?:s|secs?|seconds?)?\b", re.I)
STATUS_RE = re.compile(r"\bstatus\b", re.I)
REPLY_RE = re.compile(r"\b(?:send\s+back|reply|respond|publish|report\s+back|send)\b", re.I)
TOPIC_RE = re.compile(r"\btopic\s+(?:" + Q.format("p") + r"|(?P<pw>[A-Za-z0-9_\-/]+))", re.I)
MSG_RE = re.compile(r"\b(?:message|msg|saying|with(?:\s+the\s+text)?|text)\s+" + Q.format("m"), re.I)
BARE_Q_RE = re.compile(Q.format("b"))
INFO_RE = re.compile(r"\b(?P<item>mac(?:\s+address)?|ip(?:\s+address)?|hostname|host\s+name|uptime|"
                     r"(?:cpu\s+)?temp(?:erature)?|model)\b", re.I)
INFO_ITEMS = {"mac": "mac", "ip": "ip", "hostname": "hostname", "host": "hostname", "uptime": "uptime",
              "cpu": "cpu_temp", "temp": "cpu_temp", "temperature": "cpu_temp", "model": "model"}
SHOW_RE = re.compile(r"\b(?:show|display|put|scroll|write|print|matrix|screen)\b", re.I)
WEATHER_RE = re.compile(r"\b(?:weather|forecast|temperature outside)\b", re.I)
PLACE_RE = re.compile(r"\b(?:in|for|at)\s+(?P<place>[A-Z][\w .,'\-]*?)(?=\s+(?:and|then|today|now)\b|[?!]|$)")
COUNTDOWN_RE = re.compile(r"\b(?:count\s*down|countdown|timer)\b\D{0,20}?(?P<n>\d+)\s*(?:s|secs?|seconds?)?\b", re.I)
STOP_WORDS = {"on", "the", "led", "matrix", "screen", "display", "and", "then"}


def plan(command):
    """{"steps": [...]} or None if nothing was recognised."""
    found = []      # (position, step)

    if WEATHER_RE.search(command) and not BARE_Q_RE.search(command):
        wants_reply, wants_show = bool(REPLY_RE.search(command)), bool(SHOW_RE.search(command))
        output = "both" if wants_reply and wants_show else ("reply" if wants_reply else "matrix")
        args = {"output": output}
        p = PLACE_RE.search(command)
        if p:
            args["place"] = p.group("place").strip(" .,")
        return {"steps": [{"skill": "weather", "args": args}]}

    info = INFO_RE.search(command)
    if info and not BARE_Q_RE.search(command):          # a board fact, not quoted text to show
        item = INFO_ITEMS[info.group("item").split()[0].lower()]
        wants_reply, wants_show = bool(REPLY_RE.search(command)), bool(SHOW_RE.search(command))
        output = "both" if wants_reply and wants_show else ("reply" if wants_reply else "matrix")
        t = TOPIC_RE.search(command)
        args = {"item": item, "output": output}
        if t:
            args["topic"] = _quoted(t, "p") or t.group("pw")
        return {"steps": [{"skill": "board_info", "args": args}]}


    c = COUNTDOWN_RE.search(command)
    if c:
        args = {"seconds": int(c.group("n"))}
        q = BARE_Q_RE.search(command, c.end())
        if q:
            args["end_text"] = _quoted(q, "b")
        found.append((c.start(), {"skill": "countdown", "args": args}))
        end = q.end() if q else c.end()            # blank out the countdown part so it isn't re-read as text
        command_rest = command[:c.start()] + " " * (end - c.start()) + command[end:]
    else:
        command_rest = command

    for m in FLASH_RE.finditer(command_rest):
        text = _quoted(m, "f") or m.group("fw")
        if text and text.lower() not in STOP_WORDS:
            n = TIMES_RE.search(command)
            args = {"text": text}
            if n:
                args["times"] = int(n.group(1))
            found.append((m.start(), {"skill": "matrix_flash", "args": args}))
            break
    for m in ([] if any(s["skill"] != "countdown" for _, s in found) else TEXT_RE.finditer(command_rest)):
        text = _quoted(m, "t") or m.group("tw")
        if text and text.lower() not in STOP_WORDS:
            found.append((m.start(), {"skill": "matrix_text", "args": {"text": text}}))
            break

    m = CLEAR_RE.search(command)
    if m:
        found.append((m.start(), {"skill": "matrix_clear", "args": {}}))

    for m in WAIT_RE.finditer(command):
        found.append((m.start(), {"skill": "wait", "args": {"seconds": float(m.group("n"))}}))

    r = REPLY_RE.search(command)
    if r:
        tail = command[r.start():]
        t = TOPIC_RE.search(tail)
        topic = (_quoted(t, "p") or t.group("pw")) if t else None
        msg_m = MSG_RE.search(tail)
        msg = _quoted(msg_m, "m") if msg_m else None
        if msg is None:                     # 'reply "ok"': the first quoted string after the verb
            q = BARE_Q_RE.search(tail)
            msg = _quoted(q, "b") if q else None
        if STATUS_RE.search(tail) and not msg:
            step = {"skill": "get_status", "args": {"topic": topic}}
        else:
            step = {"skill": "mqtt_reply", "args": {"topic": topic, "msg": msg or cfg.DEFAULT_REPLY_MSG}}
        found.append((r.start(), step))
    elif STATUS_RE.search(command):
        found.append((STATUS_RE.search(command).start(), {"skill": "get_status", "args": {}}))

    if not found:
        return None
    found.sort(key=lambda p: p[0])
    return {"steps": [s for _, s in found]}
