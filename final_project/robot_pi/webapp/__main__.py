"""Rocky's driving app: a web page with a joystick, for a phone or a computer.

    python -m webapp --dry-run      # nothing moves: try the app without the robot
    python -m webapp                # real robot

Open the printed address on a device on the same Wi-Fi. The part after # is the
access code: without it nobody else on the network can drive the robot. It is kept
in ~/.config/rocky/app_code (delete that file to get a new code).

Nothing moves until someone presses "Stand up" in the app. Ctrl+C here = freeze
and exit, holding.

The page is webapp/index.html; the driving is pentapod/drive.py. Standard library
only. The page sends the joystick heading several times a second; if that stops
(app closed, Wi-Fi lost), Drive finishes the step and stands.
"""

from __future__ import annotations

import argparse
import hmac
import json
import logging
import os
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pentapod import config
from pentapod.drive import Drive
from pentapod.gait import GaitError
from pentapod.motion import Robot
from pentapod.trot import trot_params
from skillserver.claw import open_claw
from skillserver.fakebus import FakeBus
from tools.console import other_server_running
from tools.pose import shutdown_settings

PAGE = Path(__file__).with_name("index.html")
CODE_FILE = Path("~/.config/rocky/app_code").expanduser()
DRIVER_S = 1.0          # nobody else can drive until the driver is silent this long
MAX_BODY = 1000


class App:
    """What the page can ask for. Owns one Drive at a time (a new one per "Stand up")."""

    def __init__(self, make_drive, dry_run: bool):
        self._make = make_drive
        self.dry_run = dry_run
        self.note = ""
        self._lock = threading.Lock()
        self._started = False
        self.drv: Drive = make_drive(self._say)
        self._driver: str | None = None
        self._driver_until = 0.0
        self._seq: dict[str, int] = {}

    def _say(self, text: str) -> None:
        self.note = text
        print("  " + text, flush=True)

    def control(self, who: str, seq: int, heading: float | None) -> dict:
        """The page's regular message: where the joystick points (None = released)."""
        busy = False
        with self._lock:
            if seq > self._seq.get(who, -1):       # drop messages that arrive late
                if len(self._seq) > 100:
                    self._seq.clear()
                self._seq[who] = seq
                now = time.monotonic()
                mine = self._driver == who
                if heading is None:
                    if mine:
                        self.drv.stop()
                        self._driver = None
                elif mine or self._driver is None or now > self._driver_until:
                    self._driver, self._driver_until = who, now + DRIVER_S
                    self.drv.drive(heading)
                else:
                    busy = True
        return {**self.status(), "busy": busy}

    def do(self, action: str, value=None) -> dict:
        with self._lock:
            d = self.drv
            if action == "freeze":
                if self._started:
                    d.freeze()
            elif action == "start":
                if self._started and not d.alive():       # parked: begin again
                    speed = d.speed
                    self.drv = d = self._make(self._say)
                    d.set_speed(speed)
                    self._started = False
                if not self._started:
                    self._started = True
                    d.start()
            elif action == "reset":
                d.reset()
            elif action == "claw" and value in ("open", "close"):
                if self._started:
                    d.claw(value == "open")
            elif action == "speed":
                d.set_speed(float(value))
            elif action == "park":
                if self._started and d.state != "frozen":
                    d.quit()
            else:
                raise ValueError(f"unknown action {action!r}")
        return self.status()

    def status(self) -> dict:
        s = self.drv.status()
        if not self._started:
            s["state"] = "off"
        return {**s, "note": self.note, "dry_run": self.dry_run}

    def close(self) -> None:
        if self._started and self.drv.alive():
            self.drv.freeze()
            self.drv.quit()
            self.drv.join(3)


def make_handler(app: App, code: str):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"      # keep the connection: a message every ~120 ms
        timeout = 30
        disable_nagle_algorithm = True

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj: dict) -> None:
            self._send(status, json.dumps(obj).encode(), "application/json")

        def do_GET(self):
            if self.path.split("?")[0] == "/":
                self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", ""))
            except ValueError:
                n = -1
            if not 0 <= n <= MAX_BODY:
                self.close_connection = True
                return self._json(413, {"error": "bad length"})
            raw = self.rfile.read(n)
            if not hmac.compare_digest(self.headers.get("X-Rocky-Code", "").encode(),
                                       code.encode()):
                return self._json(401, {"error": "wrong code"})
            try:
                m = json.loads(raw)
                if self.path == "/api/control":
                    h = m["heading"]
                    if h is not None:
                        h = float(h)
                        if not -720 <= h <= 720:       # also refuses nan
                            raise ValueError("bad heading")
                    out = app.control(str(m["id"])[:40], int(m["seq"]), h)
                elif self.path == "/api/do":
                    out = app.do(m["action"], m.get("value"))
                else:
                    return self._json(404, {"error": "not found"})
            except (ValueError, KeyError, TypeError, AttributeError, GaitError) as e:
                return self._json(400, {"error": str(e)})
            self._json(200, out)

        def log_message(self, *a):
            pass

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


def load_code(path: Path = CODE_FILE) -> str:
    if path.exists():
        code = path.read_text().strip()
        if len(code) >= 8:
            return code
    path.parent.mkdir(parents=True, exist_ok=True)
    code = "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(10))
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(code + "\n")
    return code


def lan_ip() -> str | None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))       # UDP: sends nothing, just picks a route
            return s.getsockname()[0]
        except OSError:
            return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="nothing moves")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="0.0.0.0", help="127.0.0.1 = this machine only")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="  ! %(message)s")
    pid = None if a.dry_run else other_server_running()
    if pid:
        print(f"The skill server is running (pid {pid}). Stop it first: only one program "
              "can drive the servos.")
        return 1

    cfg = config.load()
    speed = cfg.get("trot", {}).get("max_speed_dps") or cfg["motion"]["max_speed_dps"]
    params = trot_params(cfg, phase_ms=300)
    robot = None
    app = None
    try:
        robot = Robot(cfg, bus=FakeBus(config.load_servos()) if a.dry_run else None)
        claw = open_claw(cfg.get("claw"), dry_run=a.dry_run)
        app = App(lambda say: Drive(robot, params, speed, claw, shutdown_settings(), say=say),
                  a.dry_run)
        code = load_code()
        srv = Server((a.host, a.port), make_handler(app, code))
        print("Rocky app" + (" (DRY RUN: nothing moves)" if a.dry_run else "") + ". Open:")
        if a.host == "0.0.0.0":
            for h in (lan_ip(), socket.gethostname() + ".local"):
                if h:
                    print(f"  http://{h}:{a.port}/#{code}")
        print(f"  http://localhost:{a.port}/#{code}   (on this machine, or VS Code port forwarding)")
        print("Ctrl+C = freeze and exit.\n", flush=True)
        srv.serve_forever()
    except KeyboardInterrupt:
        print()
    except OSError as e:
        print(f"Can't start: {e}")
        return 1
    finally:
        if app:
            app.close()
        if robot:
            robot.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
