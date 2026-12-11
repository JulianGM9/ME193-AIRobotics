"""Shutdown protocol (dry run, no MQTT): claw released, legs to stand; never when
e-stopped; a second Ctrl+C / SIGTERM aborts it and holds.

    python -m unittest tests.test_shutdown
"""
import threading
import time
import unittest
import uuid

from skillserver.server import SkillServer, load_config


class TestShutdown(unittest.TestCase):
    def setUp(self):
        cfg = load_config()
        cfg["logging"] = {"file": "logs/test_shutdown.jsonl"}
        self.srv = s = SkillServer(cfg, dry_run=True)
        s.refresh_health()
        s._threads = [threading.Thread(target=s.executor, daemon=True)]
        s._threads[0].start()
        s.brain_last = time.monotonic()
        threading.Thread(target=self._brain, daemon=True).start()

    def tearDown(self):
        self.srv._quit.set()
        self.srv._logf.close()

    def _brain(self):
        while not self.srv._quit.is_set():
            self.srv.brain_last = time.monotonic()
            time.sleep(0.3)

    def run_skill(self, name, args=None):
        self.srv.dispatch(uuid.uuid4().hex, name, args or {}, time.perf_counter())
        time.sleep(0.2)
        while self.srv.current is not None:
            time.sleep(0.05)

    def test_from_sit_opens_claw_and_stands(self):
        self.run_skill("sit")
        self.run_skill("claw", {"action": "close"})
        self.srv.shutdown()
        time.sleep(0.3)
        self.srv.refresh_health()
        self.assertEqual(self.srv.claw.state, "open")
        self.assertEqual(self.srv.health.pose, "stand")
        self.assertIn("legs to stand", self.srv.shutdown_summary)

    def test_mid_walk_goes_straight_to_stand(self):
        self.run_skill("stand")
        self.srv.dispatch(uuid.uuid4().hex, "walk", {"toward_leg": 2, "steps": 6},
                          time.perf_counter())
        time.sleep(4.5)                               # frozen mid-step by the shutdown
        self.srv.shutdown()
        time.sleep(0.3)
        self.srv.refresh_health()
        self.assertEqual(self.srv.health.pose, "stand")
        self.assertIn("legs to stand", self.srv.shutdown_summary)

    def test_estopped_never_moves(self):
        self.run_skill("stand")
        self.run_skill("claw", {"action": "close"})
        self.srv.freeze("stopped", "estop", latched=True)
        self.srv.shutdown()
        self.srv.refresh_health()
        self.assertEqual(self.srv.claw.state, "closed")
        self.assertEqual(self.srv.health.pose, "stand")
        self.assertIn("no shutdown moves", self.srv.shutdown_summary)

    def test_second_signal_aborts_and_holds(self):
        self.run_skill("sit")
        self.srv.request_quit()                       # first Ctrl+C: quit requested
        t = threading.Thread(target=self.srv.shutdown)
        t.start()
        time.sleep(0.4)                               # claw / legs moving
        self.srv.request_quit()                       # second Ctrl+C: abort
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertIn("stopped early", self.srv.shutdown_summary)


if __name__ == "__main__":
    unittest.main()
