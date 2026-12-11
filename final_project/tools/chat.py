"""Chat with the board over MQTT from a terminal.

    cd final_project
    ../.venv/bin/python tools/chat.py
    ../.venv/bin/python tools/chat.py --voice [--mic N]     # start with push-to-talk on

Type a command and press Enter; it is published to ME193/q/Julian/cmd. You'll see:
  you      what you sent
  board    every reply, labelled with the topic it arrived on
  ...      progress from /status: thinking, each skill as it runs, then the result and time
Robot traffic (ME193/q/Julian/robot/...) is summarised: each skill sent to the Pi and its acks
(accepted / started / done ...), estops, and robot state changes. The once-a-second heartbeats
are not printed; /robot shows the latest one.
Replies to other topics work too: any ME193/... topic you mention in a command is subscribed
to automatically, and `/watch <topic>` adds one by hand.

Chat commands:
  /status          ask for the full status
  /robot           the robot's latest heartbeat (state, latched, pose, dry_run, ...)
  /watch <topic>   also show messages on another topic (must start with ME193/)
  /quiet           toggle the progress lines
  /voice           toggle push-to-talk: then Enter on an empty line = start talking, Enter = send.
                   Saying just "stop" (or "halt"/"freeze") estops the robot directly, no LLM.
  /quit            leave (Ctrl+C or Ctrl+D also work)
Anything else, including "stop", goes to the board as a command.
"""

import json
import os
import re
import sys
import threading
import time
import uuid

try:
    import readline                                 # keeps what you're typing when a line is printed
except ImportError:
    readline = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import paho.mqtt.client as mqtt
from paho.mqtt.subscribeoptions import SubscribeOptions

HOST, PORT, PATH = "test.mosquitto.org", 8080, "/mqtt"
NAME = os.environ.get("ME193_BASE", "Julian")      # ME193_BASE=Julian-test for the test base
CMD = f"ME193/q/{NAME}/cmd"
STATUS = f"ME193/q/{NAME}/status"
ROBOT = f"ME193/q/{NAME}/robot/"
ESTOP = f"ME193/q/{NAME}/robot/estop"
SPOKEN_STOP = re.compile(r"^(?:stop|halt|freeze|emergency stop|stop(?: the)? robot|e ?stop)$")
TOPIC_IN_TEXT = re.compile(r"\b(ME193/[A-Za-z0-9_\-/]+)")

GREY, BLUE, GREEN, RED, BOLD, RESET = "\033[90m", "\033[94m", "\033[92m", "\033[91m", "\033[1m", "\033[0m"
if not sys.stdout.isatty():
    GREY = BLUE = GREEN = RED = BOLD = RESET = ""
PROMPT = f"{BOLD}> {RESET}" if sys.stdout.isatty() else ""
CLEAR = "\r\033[K" if sys.stdout.isatty() else ""


class Chat:
    def __init__(self, voice=False, mic=None):
        self.lock = threading.Lock()
        self.voice = None                           # tools/voice.Voice once /voice is turned on
        self.voice_on, self.mic = False, mic
        if voice:
            self.toggle_voice()
        self.watched = {f"ME193/q/{NAME}/#"}
        self.last_state = None
        self.last_job = None
        self.last_err = None
        self.sent_at = None
        self.quiet = False
        self.skill_by_id = {}                       # robot skill id -> name, to label its acks
        self.robot_hb = None
        self.robot_key = None                       # (state, latched, reason) last shown
        self.manifest_seen = None
        self.connected = threading.Event()
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"chat-{uuid.uuid4().hex[:8]}",
                             protocol=mqtt.MQTTv5, transport="websockets")
        self.c.ws_set_options(path=PATH)
        self.c.on_connect = self.on_connect
        self.c.on_message = self.on_message
        self.leaving = False
        self.c.on_disconnect = lambda *a: None if self.leaving else self.show(f"{RED}[disconnected from broker, retrying]{RESET}")

    # ---------- output ----------

    def show(self, line):
        """Print above the prompt without mangling what's being typed (best effort)."""
        with self.lock:
            typed = readline.get_line_buffer() if readline and PROMPT else ""
            sys.stdout.write(f"{CLEAR}{time.strftime('%H:%M:%S')} {line}\n{PROMPT}{typed}")
            sys.stdout.flush()

    def since_sent(self):
        return f" (+{time.perf_counter() - self.sent_at:.1f} s)" if self.sent_at else ""

    # ---------- MQTT ----------

    def on_connect(self, c, u, flags, rc, props):
        for t in self.watched:
            c.subscribe(t, options=SubscribeOptions(qos=1, noLocal=True))   # don't echo our own commands
        self.connected.set()
        self.show(f"{GREY}[connected to {HOST}:{PORT} over WebSockets; watching {', '.join(sorted(self.watched))}]{RESET}")

    def on_message(self, c, u, m):
        text = m.payload.decode(errors="replace")
        if m.topic.startswith(ROBOT):
            self.on_robot(m.topic[len(ROBOT):], text, m.retain)
        elif m.topic == STATUS:
            self.on_status(text, m.retain)
        elif m.topic == CMD:
            self.show(f"{GREEN}board{RESET} {GREY}[{m.topic}]{RESET} {text}{GREY}{self.since_sent()}{RESET}")
        else:
            self.show(f"{GREEN}board{RESET} {BOLD}[{m.topic}]{RESET} {text}{GREY}{self.since_sent()}{RESET}")

    def on_robot(self, sub, text, retained):
        """Summarise robot traffic instead of printing every heartbeat."""
        try:
            d = json.loads(text) if text else {}
        except ValueError:
            d = {}
        if sub in ("brain_heartbeat", "telemetry"):
            return
        if sub == "heartbeat":
            self.robot_hb = d
            key = (d.get("state"), d.get("latched"), d.get("reason"))
            if key != self.robot_key:
                first = self.robot_key is None
                self.robot_key = key
                lat = " LATCHED (send resume)" if d.get("latched") else ""
                why = f" ({d['reason']})" if d.get("reason") else ""
                dry = " [dry run]" if d.get("dry_run") else ""
                colour = RED if d.get("latched") or d.get("state") in ("fault", "offline") else GREY
                self.show(f"{colour}robot {'is' if first else 'now'} {d.get('state')}{lat}{why}{dry}{RESET}")
            return
        if sub == "skills":
            names = [x.get("name") for x in d.get("skills", [])] if isinstance(d.get("skills"), list) else []
            if names != self.manifest_seen:
                self.manifest_seen = names
                motion = [x["name"] for x in d.get("skills", []) if x.get("motion", True)]
                self.show(f"{GREY}robot offers: {', '.join(motion) or 'no motion skills'}"
                          f" (manifest {d.get('version', '?')}){RESET}")
            return
        if sub == "skill":
            self.skill_by_id[d.get("id")] = d.get("skill")
            self.show(f"{BLUE}-> robot{RESET} {d.get('skill')} {json.dumps(d.get('args') or {})}{GREY}{self.since_sent()}{RESET}")
            return
        if sub == "ack":
            st = d.get("state")
            name = self.skill_by_id.get(d.get("id"), "skill")
            extra = f" ({d['reason']})" if d.get("reason") else ""
            if st == "done" and d.get("result"):
                extra = f" {json.dumps(d['result'])[:80]}"
            colour = GREEN if st == "done" else RED if st in ("rejected", "error", "stopped") else GREY
            self.show(f"{colour}<- robot{RESET} {name} {st}{extra}{GREY}{self.since_sent()}{RESET}")
            return
        if sub == "estop":
            self.show(f"{RED}ESTOP sent to the robot{RESET}")

    def on_status(self, text, retained):
        try:
            s = json.loads(text)
        except ValueError:
            return
        if s.get("online") is False:
            self.show(f"{RED}[board offline]{RESET}")
            return
        state, result = s.get("state"), s.get("last_result")
        if retained and self.last_state is None:            # first status after connecting
            m = s.get("model", {})
            self.show(f"{GREY}[board {state}; planner {s.get('planner')}; model {m.get('name', '-')} "
                      f"{m.get('status', '')}; up {s.get('uptime_s', 0):.0f} s]{RESET}")
            self.last_state, self.last_job = state, (result or {}).get("job")
            self.last_err = s.get("last_error")
            return
        if state != self.last_state and not self.quiet and state not in (None, "idle"):
            self.show(f"{GREY}... {state}{self.since_sent()}{RESET}")
        if result and result.get("job") != self.last_job:
            colour = GREEN if result.get("ok") else RED
            self.show(f"{colour}{'done' if result.get('ok') else 'failed'}{RESET} {GREY}{result.get('detail', '')} "
                      f"({result.get('ms', 0) / 1000:.1f} s on the board){RESET}")
            self.last_job = result.get("job")
        err = s.get("last_error")
        if err != self.last_err:
            self.last_err = err
            if err and err.startswith(("rejected", "stopped")):
                self.show(f"{RED}{err}{RESET}")
        self.last_state = state

    # ---------- input ----------

    def watch(self, topic):
        if not topic.startswith("ME193/") or any(ch in topic for ch in "+#"):
            self.show(f"{RED}only ME193/... topics without wildcards{RESET}")
            return
        if topic not in self.watched:
            self.watched.add(topic)
            self.c.subscribe(topic, options=SubscribeOptions(qos=1, noLocal=True))
            self.show(f"{GREY}[now also watching {topic}]{RESET}")

    def send(self, line):
        for t in TOPIC_IN_TEXT.findall(line):              # follow replies to topics named in the command
            self.watch(t.rstrip("/.,"))
        self.sent_at = time.perf_counter()
        self.c.publish(CMD, line, qos=1)
        self.show(f"{BLUE}you{RESET}   {line}")

    # ---------- voice ----------

    def toggle_voice(self):
        if self.voice is None:
            try:
                from voice import Voice
            except ImportError as e:
                self.show(f"{RED}voice needs faster-whisper and sounddevice in the venv ({e}){RESET}")
                return
            self.voice = Voice(mic=self.mic)
            self.voice.load_async()
        self.voice_on = not self.voice_on
        if self.voice_on:
            self.show(f"{GREY}[voice on: press Enter on an empty line to talk, Enter again to send; "
                      f"/voice turns it off. Typing still works.]{RESET}")
        else:
            self.show(f"{GREY}[voice off]{RESET}")

    def talk(self):
        """Called on Enter with an empty line in voice mode: start, or stop and send."""
        v = self.voice
        if not v.recording:
            if not v.ready.is_set():
                self.show(f"{GREY}[speech model still loading, one moment...]{RESET}")
            try:
                mic = v.start()
            except Exception as e:                  # noqa: BLE001 - no mic / permission denied
                self.show(f"{RED}could not open the microphone: {e}{RESET}")
                return
            self.show(f"{RED}● listening{RESET} {GREY}on {mic}: speak, then press Enter{RESET}")
            return
        try:
            text, secs, took = v.stop()
        except Exception as e:                      # noqa: BLE001
            self.show(f"{RED}{e}{RESET}")
            return
        if not text:
            self.show(f"{GREY}[didn't catch anything ({secs:.1f} s of audio); press Enter to try again]{RESET}")
            return
        self.show(f"{GREY}heard ({took:.1f} s to transcribe):{RESET} {text}")
        if SPOKEN_STOP.match(re.sub(r"[^a-z ]", "", text.lower()).strip()):
            self.c.publish(ESTOP, "voice stop", qos=1)  # straight to the Pi: no board, no LLM
            self.show(f"{RED}ESTOP published to {ESTOP}{RESET} {GREY}(say or type \"resume\" to release){RESET}")
            self.send("stop")                       # and cancel whatever the board is running
            return
        self.send(text)

    def run(self):
        self.c.connect_async(HOST, PORT, keepalive=30)
        self.c.loop_start()
        if not self.connected.wait(15):
            sys.exit("could not connect to the broker")
        time.sleep(0.5)
        print(__doc__.split("Chat commands:")[1].split("Anything else")[0].rstrip())
        print(f"Commands go to {CMD}. The model takes ~7 s per command, plus the robot skill.\n")
        interactive = sys.stdin.isatty()
        try:
            while True:
                try:
                    line = input(PROMPT if interactive else "").strip()
                except EOFError:
                    if not interactive:
                        time.sleep(20)                     # piped input: wait for the replies, then leave
                    break
                if self.voice_on and (not line or self.voice.recording):
                    self.talk()                     # Enter while recording always stops it
                    continue
                if not line:
                    continue
                if line == "/quit":
                    break
                if line == "/voice":
                    self.toggle_voice()
                elif line == "/quiet":
                    self.quiet = not self.quiet
                    self.show(f"{GREY}[progress lines {'off' if self.quiet else 'on'}]{RESET}")
                elif line.startswith("/watch "):
                    self.watch(line.split(None, 1)[1].strip())
                elif line == "/robot":
                    self.show(f"{GREY}robot: {json.dumps(self.robot_hb) if self.robot_hb else 'no heartbeat seen'}{RESET}")
                elif line == "/status":
                    self.sent_at = time.perf_counter()
                    self.c.publish(CMD, "/status", qos=1)
                    self.show_full_status()
                else:
                    self.send(line)
        except KeyboardInterrupt:
            pass
        print()
        self.leaving = True
        self.c.loop_stop()
        self.c.disconnect()

    def show_full_status(self):
        got = threading.Event()

        def once(c, u, m):
            if m.topic == STATUS and not m.retain:
                try:
                    s = json.loads(m.payload)
                except ValueError:
                    return
                self.show(f"{GREY}status: {json.dumps({k: s[k] for k in ('state', 'planner', 'model', 'last_cmd', 'last_result', 'last_error', 'queue', 'counts', 'uptime_s') if k in s})}{RESET}")
                got.set()

        self.c.message_callback_add(STATUS, once)
        got.wait(5)
        self.c.message_callback_remove(STATUS)


if __name__ == "__main__":
    mic = sys.argv[sys.argv.index("--mic") + 1] if "--mic" in sys.argv else None   # name or number
    Chat(voice="--voice" in sys.argv, mic=mic).run()
