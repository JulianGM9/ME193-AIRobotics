"""Offline tests for the driving app's server (simulated servos and claw).

    python -m unittest tests.test_webapp
"""
import json
import threading
import time
import unittest
import urllib.error
import urllib.request

from pentapod import config
from pentapod.drive import Drive
from pentapod.motion import Robot
from pentapod.trot import trot_params
from skillserver.claw import open_claw
from skillserver.fakebus import FakeBus
from webapp.__main__ import App, Server, make_handler


class TestWebApp(unittest.TestCase):
    def setUp(self):
        cfg = config.load()
        robot = Robot(cfg, bus=FakeBus(config.load_servos()))
        claw = open_claw(cfg["claw"], dry_run=True)
        claw.pwm.us = claw.us = 1000                    # closed
        self.app = App(lambda say: Drive(robot, trot_params(cfg, phase_ms=300), 90, claw,
                                         {"open_claw": False}, hold_s=0.4, say=lambda s: None),
                       dry_run=True)
        self.srv = Server(("127.0.0.1", 0), make_handler(self.app))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        self.seq = 0

    def tearDown(self):
        self.app.close()
        self.srv.shutdown()
        self.srv.server_close()

    def post(self, path, body, kind="application/json"):
        req = urllib.request.Request(self.url + path, json.dumps(body).encode(),
                                     {"Content-Type": kind})
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    def do(self, action, value=None):
        return self.post("/api/do", {"action": action, "value": value})

    def ctl(self, heading, who="a", seq=None):
        self.seq += 1
        return self.post("/api/control", {"id": who, "seq": self.seq if seq is None else seq,
                                          "heading": heading})[1]

    def wait(self, state, who="a", heading=None):
        end = time.monotonic() + 15
        while self.ctl(heading, who)["state"] != state:
            self.assertLess(time.monotonic(), end, f"still {self.app.status()}")
            time.sleep(0.03)

    def test_page_loads_and_other_sites_cannot_send_commands(self):
        with urllib.request.urlopen(self.url + "/", timeout=3) as r:
            self.assertIn(b"Drive Rocky", r.read())
        self.assertEqual(self.post("/api/do", {"action": "start"}, "text/plain")[0], 415)
        self.assertEqual(self.app.status()["state"], "off")

    def test_bad_messages(self):
        self.assertEqual(self.do("dance")[0], 400)
        self.assertEqual(self.do("speed", 500)[0], 400)
        self.assertEqual(self.do("speed", None)[0], 400)
        self.assertEqual(self.post("/api/control", [1])[0], 400)
        self.assertEqual(self.post("/api/control", {"id": "a", "seq": 1, "heading": float("nan")})[0], 400)
        self.assertEqual(self.post("/api/do", {"action": "x" * 2000})[0], 413)

    def test_nothing_moves_before_start(self):
        self.ctl(0)
        self.do("freeze")
        self.assertEqual(self.ctl(None)["state"], "off")

    def test_one_driver_at_a_time_but_anyone_can_freeze(self):
        self.do("start")
        self.wait("standing")
        self.wait("walking", "a", 0)
        self.assertTrue(self.ctl(180, "b")["busy"])
        self.assertFalse(self.ctl(None, "b")["busy"])
        self.assertFalse(self.app.status()["stopping"])   # b letting go doesn't stop a
        self.do("freeze")
        self.wait("frozen")

    def test_turn_message(self):
        self.do("start")
        self.wait("standing")
        for _ in range(10):
            self.seq += 1
            code, s = self.post("/api/control", {"id": "a", "seq": self.seq, "heading": None, "turn": -1})
            time.sleep(0.05)
        self.assertEqual((code, s["turning"], s["direction"]), (200, True, "turning right"))
        self.assertEqual(self.post("/api/control",
                                   {"id": "a", "seq": 999, "heading": None, "turn": 5})[0], 400)
        self.ctl(None)
        self.wait("standing")

    def test_late_message_is_ignored(self):
        self.do("start")
        self.wait("standing")
        self.ctl(None, seq=10**6)
        self.ctl(0, seq=5)
        self.assertIsNone(self.app.drv._want)

    def test_speed_change_mid_step_park_and_restart(self):
        self.do("start")
        self.wait("standing")
        self.wait("walking", "a", 0)
        for v in (30, 90, 45, 90):
            self.assertEqual(self.do("speed", v)[1]["speed"], v)
            end = time.monotonic() + 0.4
            while time.monotonic() < end:
                self.assertEqual(self.ctl(0)["state"], "walking")
                time.sleep(0.05)
        self.do("park")
        self.wait("off")
        self.do("start")
        self.wait("standing")


if __name__ == "__main__":
    unittest.main()
