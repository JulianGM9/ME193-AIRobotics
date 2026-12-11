"""Stage 3 planner: the local model, constrained by the plan grammar.

- Talks to llama-server (Arduino's arduino:llm brick) over HTTP on the board; nothing leaves it.
- Every request carries the JSON schema from the skill registry as a grammar, so the reply is
  always a well-formed {"steps": [...]} using known skills and argument names. The validator
  still checks values (topics, grounding, limits) afterwards.
- The prompt is byte-identical every time (prompt.py), so llama-server keeps it cached.
- warmup() runs once in the background: it loads the model and caches the prompt (~70 s cold).
  Until then, and whenever the server is unreachable, commands go to the keyword planner, and
  the job result says which planner was used.
- cancel() closes the in-flight request, so "stop" doesn't wait for the model to finish.
- Stage 4: the prompt and grammar come from the catalog snapshot the agent passes in (board
  skills + the robot's manifest). rewarm() re-caches the prompt in the background when the
  manifest changes, so the first robot command doesn't pay for it.
"""

import http.client
import json
import threading
import time
from urllib.parse import urlparse

from . import config as cfg
from . import planner_keyword
from .catalog import Catalog
from .validator import PlanError


class LLMPlanner:
    uses_catalog = True

    def __init__(self, state, url=cfg.LLM_URL, model=cfg.LLM_MODEL):
        u = urlparse(url)
        self.host, self.port = u.hostname, u.port or 80
        self.model = model
        self.state = state
        self.catalog = Catalog()                # the latest one seen (warmup uses it)
        self._ask_lock = threading.Lock()       # one request at a time (llama-server has one slot)
        self.ready = False
        self.last_used = "keyword"
        self._conn = None
        self._cancelled = False
        self._lock = threading.Lock()
        state.update(notify=False, planner="llm", model={"name": model, "loaded": False, "status": "starting"})

    # ---------- HTTP ----------

    def _request(self, method, path, body=None, timeout=cfg.LLM_TIMEOUT_S):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        with self._lock:
            self._conn = conn
        try:
            conn.request(method, path, body=json.dumps(body) if body is not None else None,
                         headers={"Content-Type": "application/json"})
            r = conn.getresponse()
            data = r.read()
            if r.status != 200:
                raise RuntimeError(f"llama-server HTTP {r.status}: {data[:200]!r}")
            return json.loads(data)
        finally:
            with self._lock:
                self._conn = None
            conn.close()

    def cancel(self):
        """Called by estop from another thread: abort the request in flight, if any."""
        with self._lock:
            conn = self._conn
            self._cancelled = True
        if conn is not None and conn.sock is not None:
            try:
                conn.sock.shutdown(2)
            except OSError:
                pass
            if self.ready:                          # an aborted request loses llama-server's prompt cache
                threading.Timer(1.0, self.rewarm, args=(self.catalog,)).start()   # (Stage 4: next command took 117 s)

    def _ask(self, command, catalog=None, timeout=cfg.LLM_TIMEOUT_S):
        catalog = catalog or self.catalog
        body = {"model": self.model, "messages": catalog.messages(command), "max_tokens": cfg.LLM_MAX_TOKENS,
                "temperature": 0, "cache_prompt": True,
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": "plan", "schema": catalog.json_schema()}}}
        t0 = time.monotonic()
        with self._ask_lock:
            r = self._request("POST", "/v1/chat/completions", body, timeout=timeout)
        choice = r["choices"][0]
        t = r.get("timings", {})
        info = {"ms": round((time.monotonic() - t0) * 1000), "prompt_n": t.get("prompt_n"),
                "gen_n": t.get("predicted_n"), "tg_tok_s": round(t.get("predicted_per_second", 0), 1)}
        if choice.get("finish_reason") == "length":
            raise PlanError(f"model output cut off at {cfg.LLM_MAX_TOKENS} tokens")
        return json.loads(choice["message"]["content"]), info

    # ---------- startup ----------

    def warmup(self):
        """Wait for the server, load the model and cache the prompt. Runs in its own thread."""
        t0 = time.monotonic()
        self._model_status("waiting for llama-server")
        while True:
            try:
                self._request("GET", "/health", timeout=5)
                break
            except Exception:
                if time.monotonic() - t0 > cfg.LLM_START_TIMEOUT_S:
                    self._model_status("llama-server not reachable: using keyword planner")
                    return
                time.sleep(2)
        # The robot's manifest is retained, so it arrives within a second or two of the MQTT
        # connection. Wait briefly for it, so warmup caches the prompt with the robot section
        # instead of caching it twice (Stage 4 bench: the first command took 106 s otherwise).
        t_wait = time.monotonic()
        while self.catalog.manifest_version is None and time.monotonic() - t_wait < cfg.LLM_WARMUP_MANIFEST_WAIT_S:
            time.sleep(0.2)
        info = None
        warm_cat = self.catalog
        for attempt in range(1, cfg.LLM_WARMUP_TRIES + 1):
            self._model_status(f"loading model and caching the prompt (try {attempt})")
            try:
                _, info = self._ask("clear the matrix", warm_cat, timeout=cfg.LLM_WARMUP_TIMEOUT_S)
                break
            except Exception as e:
                self._model_status(f"warmup try {attempt} failed: {type(e).__name__}: {e}"[:150])
                time.sleep(5)
        if info is None:
            return
        self.ready = True
        if warm_cat is not self.catalog:            # the manifest changed during warmup: cache the new prompt now
            self.rewarm(self.catalog)
        self.state.update(model={"name": self.model, "loaded": True, "status": "ready",
                                 "warmup_s": round(time.monotonic() - t0, 1), "warmup_prompt_n": info["prompt_n"]})

    def rewarm(self, catalog):
        """The catalog changed (new manifest): cache the new prompt in the background."""
        self.catalog = catalog
        if not self.ready:
            return                                  # warmup() will use the new catalog
        def run():
            t0 = time.monotonic()
            self._model_status(f"re-caching prompt for {catalog.version}")
            try:
                _, info = self._ask("clear the matrix", catalog, timeout=cfg.LLM_WARMUP_TIMEOUT_S)
                self._model_status(f"ready ({catalog.version}, re-cached in {time.monotonic() - t0:.1f} s, "
                                   f"{info['prompt_n']} new prompt tokens)")
            except Exception as e:
                self._model_status(f"re-cache failed ({type(e).__name__}); the next command pays for it")
        threading.Thread(target=run, name="llm-rewarm", daemon=True).start()

    def _model_status(self, status):
        m = dict(self.state.get("model"))
        m["status"] = status
        self.state.update(model=m)

    # ---------- the planner interface used by core.Agent ----------

    def __call__(self, command, catalog=None):
        if not self.ready:
            self.last_used = "keyword (model not ready)"
            return planner_keyword.plan(command)
        self.last_used = "llm"
        self._cancelled = False
        try:
            plan, info = self._ask(command, catalog)
        except PlanError:
            raise
        except Exception as e:
            if self._cancelled:
                raise                               # stop closed the request: core reports "cancelled"
            self.last_used = f"keyword (llm error: {type(e).__name__})"
            return planner_keyword.plan(command)
        m = dict(self.state.get("model"))
        m["last"] = info
        self.state.update(notify=False, model=m)
        return plan
