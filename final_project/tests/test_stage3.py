"""Stage 3 planner tests on the laptop: a fake llama-server, the real agent and planner code."""

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "board" / "llmagent" / "python"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent import config as cfg              # noqa: E402
from agent.core import Agent                 # noqa: E402
from agent.planner_llm import LLMPlanner     # noqa: E402
from agent.skills import plan_json_schema    # noqa: E402
from test_stage1 import FakeBoard, send, wait_idle      # noqa: E402


class FakeLlama:
    """Answers /health and /v1/chat/completions with a canned plan after `delay` seconds."""

    def __init__(self, reply, delay=0.0):
        self.reply, self.delay, self.requests = reply, delay, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, obj):
                data = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

            def do_GET(self):
                self._send({"status": "ok"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                time.sleep(outer.delay if body["messages"][-1]["content"] != "clear the matrix" else 0)
                self._send({"choices": [{"message": {"content": json.dumps(outer.reply)}, "finish_reason": "stop"}],
                            "timings": {"prompt_n": 30, "predicted_n": 20, "predicted_per_second": 4.0}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()


def dead_url():
    """A local port nothing listens on (connections are refused immediately)."""
    import socket
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"http://127.0.0.1:{port}"


PLAN = {"steps": [{"skill": "matrix_flash", "args": {"text": "hello julian", "times": 5}}]}


def make_llm_agent(server_url):
    cfg.LLM_WARMUP_MANIFEST_WAIT_S = 0          # no robot in these tests: don't wait for a manifest
    b = FakeBoard(scroll_ms=0)
    a = Agent(b.bridge, b.publish, planner=None, planner_name="llm")
    a.planner = LLMPlanner(a.state, url=server_url, model="test-model")
    return a, b


def wait_ready(a, timeout=5):
    t0 = time.time()
    while not a.planner.ready and time.time() - t0 < timeout:
        time.sleep(0.02)
    assert a.planner.ready, a.state.get("model")


def test_uses_model_with_grammar_after_warmup():
    srv = FakeLlama(PLAN)
    a, b = make_llm_agent(srv.url)
    a.start()
    wait_ready(a)
    send(a, "flash hello julian 5 times")
    wait_idle(a)
    req = srv.requests[-1]
    assert req["response_format"]["json_schema"]["schema"] == plan_json_schema()
    assert req["model"] == "test-model" and req["temperature"] == 0
    assert ("matrix_flash", "hello julian", 5, cfg.FLASH_MS_DEFAULT) in b.calls
    assert a.state.get("last_result")["detail"].startswith("[llm]")
    assert a.state.get("model")["loaded"]
    srv.close()


def test_keyword_fallback_when_server_is_down():
    a, b = make_llm_agent(dead_url())      # nothing listens here
    a.planner.ready = True                            # pretend warmup had worked, then the server died
    a.start()
    send(a, 'show "Hi"')
    wait_idle(a)
    assert ("matrix_text", "Hi", cfg.SCROLL_MS_DEFAULT) in b.calls
    assert "keyword (llm error" in a.state.get("last_result")["detail"]


def test_keyword_planner_used_before_warmup_finishes():
    a, b = make_llm_agent(dead_url())
    a.start()
    send(a, 'show "Hi"')
    wait_idle(a)
    assert a.state.get("last_result")["detail"].startswith("[keyword (model not ready)]")


def test_stop_aborts_a_slow_model_request():
    srv = FakeLlama(PLAN, delay=3.0)
    a, b = make_llm_agent(srv.url)
    a.start()
    wait_ready(a)
    send(a, "flash hello julian 5 times")
    time.sleep(0.3)
    assert a.state.get("state") == "thinking"
    t0 = time.perf_counter()
    send(a, "stop")
    t = time.time()
    while a.state.get("last_result") is None and time.time() - t < 2:
        time.sleep(0.01)
    assert time.perf_counter() - t0 < 1.0                  # didn't wait for the 3 s "inference"
    assert a.state.get("last_result")["detail"] == "cancelled by stop"
    assert not any(c[0] == "matrix_flash" for c in b.calls)
    srv.close()


def test_grammar_schema_allows_refusal_and_lists_every_skill():
    s = plan_json_schema()
    assert s["properties"]["steps"]["minItems"] == 0
    names = {o["properties"]["skill"]["const"] for o in s["properties"]["steps"]["items"]["oneOf"]}
    assert names == {"matrix_text", "matrix_flash", "matrix_clear", "mqtt_reply", "board_info", "weather", "countdown", "get_status", "wait", "stop", "robot_imu"}
