"""Simulated GUI screenshots for the report: feeds the real GUI made-up MQTT messages (no board or
robot needed). Timings shown are illustrative, not measured.

    ../.venv/bin/python tools/gui_screenshots.py docs/figures   # -> ui_running.png, ui_done.png
"""
import sys, json
sys.path.insert(0, "tools")
import gui
gui.Bus.start = lambda self: None
gui.Bus.publish = lambda self, t, x: None
from PyQt6.QtWidgets import QApplication
app = QApplication(sys.argv); app.setStyle("Fusion"); app.setStyleSheet(gui.STYLE)
w = gui.Window(); w.show(); w.resize(1440, 1000)
from PyQt6.QtWidgets import QSplitter
from PyQt6.QtCore import Qt
def layout(top=700):
    for sp in w.findChildren(QSplitter):
        if sp is w.vsplit: sp.setSizes([900, 80])
        elif sp.orientation() == Qt.Orientation.Vertical: sp.setSizes([top, 175])
    from PyQt6.QtWidgets import QPlainTextEdit, QTextEdit
    for t in [w.log]:
        t.verticalScrollBar().setValue(t.verticalScrollBar().maximum())
    app.processEvents()
    app.processEvents()
OUT = sys.argv[1]
S, R = gui.STATUS, gui.ROBOT
MODEL = {"name": "Qwen3.5-0.8B-Q4_0", "status": "ready (robot-0.3.0)", "warmup_s": 112}
def pump():
    for _ in range(8): app.processEvents()
def st(**k):
    base = {"state": "idle", "planner": "llm", "model": MODEL, "uptime_s": 900,
            "manifest": {"version": "0.3.0", "status": "ok", "skills": ["get_state", "stand", "sit", "walk", "wave"]}}
    base.update(k); w.on_message(S, json.dumps(base), False); pump()
def rob(sub, d, r=False): w.on_message(R + sub, json.dumps(d), r); pump()
def alive(state="idle", pose="stand"):
    rob("brain_heartbeat", {"v": 1, "ts": 1, "sig": "x"})
    rob("heartbeat", {"v": 1, "state": state, "latched": False, "dry_run": False, "pose": pose})
w.on_connected(True)
man = {"v":1,"version":"0.3.0","robot":{"name":"rocky","legs":5,"dry_run":False},"skills":[
 {"name":"get_state","description":"Report pose and state","args":{},"max_duration_s":1,"motion":False},
 {"name":"stand","description":"Stand up on all five legs","args":{},"max_duration_s":25,"motion":True},
 {"name":"sit","description":"Lower the body onto its belly","args":{},"max_duration_s":12,"motion":True},
 {"name":"walk","description":"Walk toward leg N (1-5)","args":{"steps":{"type":"int","min":1,"max":10,"default":4},"toward_leg":{"type":"int","min":1,"max":5}},"max_duration_s":45,"motion":True},
 {"name":"wave","description":"Wave one leg: lift it high and shake it side to side.","args":{"leg":{"type":"int","min":1,"max":5},"shakes":{"type":"int","min":1,"max":5,"default":3}},"max_duration_s":25,"motion":True}]}
rob("skills", man, True)
st(matrix={"op": "matrix_clear", "n": 1}); alive(pose="sit")
# an earlier finished command, so the log has history
c0 = "sit down"
w.send(c0)
st(state="executing:sit", last_cmd=c0, plan={"steps": ["sit"], "step": 1})
rob("skill", {"id": "s0", "skill": "sit", "args": {}})
rob("ack", {"id": "s0", "state": "done", "result": {"pose": "sit", "moved": True, "duration_s": 7.8}})
st(last_cmd=c0, plan={"steps": ["sit"], "step": 1}, last_result={"job": "j1", "ok": True, "detail": "[llm] sit done", "ms": 16900})
# the command being shown
cmd = 'Show "HI" on the matrix, stand up, wave leg 1 three times, then reply "hello"'
P = {"steps": ["matrix_text", "stand", "wave", "mqtt_reply"]}
w.send(cmd)
st(last_cmd=cmd, queue=1, last_result={"job": "j1", "ok": True, "detail": "[llm] sit done", "ms": 16900})
st(state="thinking", last_cmd=cmd, plan={**P, "step": 0})
st(state="executing:matrix_text", last_cmd=cmd, plan={**P, "step": 1}, matrix={"op": "matrix_text", "n": 2, "text": "HI", "speed_ms": 90})
st(state="executing:stand", last_cmd=cmd, plan={**P, "step": 2}, matrix={"op": "matrix_text", "n": 2, "text": "HI", "speed_ms": 90})
rob("skill", {"id": "a", "skill": "stand", "args": {}})
rob("ack", {"id": "a", "state": "accepted"}); rob("ack", {"id": "a", "state": "started", "max_duration_s": 25})
rob("ack", {"id": "a", "state": "done", "result": {"pose": "stand", "moved": True, "duration_s": 9.4}})
st(state="executing:wave", last_cmd=cmd, plan={**P, "step": 3}, matrix={"op": "matrix_text", "n": 2, "text": "HI", "speed_ms": 90})
rob("skill", {"id": "b", "skill": "wave", "args": {"leg": 1, "shakes": 3}})
rob("ack", {"id": "b", "state": "accepted"}); rob("ack", {"id": "b", "state": "started", "max_duration_s": 25})
w.skills.tree.setCurrentItem(w.skills.robot_group.child(4)); alive("executing"); w.tick(); pump()
layout(); w.grab().save(f"{OUT}/ui_running.png")
rob("ack", {"id": "b", "state": "done", "result": {"leg": 1, "shakes": 3, "moved": True, "duration_s": 8.6}})
w.on_message("ME193/q/Julian/cmd", "hello", False); pump()
st(last_cmd=cmd, plan={**P, "step": 4}, matrix={"op": "matrix_text", "n": 2, "text": "HI", "speed_ms": 90},
   last_result={"job": "j2", "ok": True, "detail": '[llm] showed "HI"; stand done; wave done; replied "hello"', "ms": 31200})
alive(); w.tick(); pump()
layout(760); w.grab().save(f"{OUT}/ui_done.png")
print("clip", w.centralWidget().verticalScrollBar().maximum(), [i["state"] for i in w.step_info])
