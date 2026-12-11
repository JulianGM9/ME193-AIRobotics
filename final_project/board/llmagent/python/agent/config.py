"""Every name, topic and limit in one place (PLAN.md sections 2, 3 and 7)."""

import os
from pathlib import Path

NAME = "Julian"
# CONTRACT v0.2: tests, mocks and simulators use the base ME193/q/Julian-test, never the real one.
# The board runs on the test base if python/TEST_MODE exists (deploy.sh --test); laptop tools
# use ME193_BASE=Julian-test.
TEST_MODE = (Path(__file__).resolve().parent.parent / "TEST_MODE").exists()
BASE_NAME = os.environ.get("ME193_BASE") or (f"{NAME}-test" if TEST_MODE else NAME)

# ---------- MQTT ----------
BROKER_HOST = "test.mosquitto.org"
BROKER_PORT = 8080                  # MQTT over plain WebSockets
BROKER_WS_PATH = "/mqtt"
CMD_TOPIC = f"ME193/q/{BASE_NAME}/cmd"
STATUS_TOPIC = f"ME193/q/{BASE_NAME}/status"
DEFAULT_REPLY_TOPIC = CMD_TOPIC     # confirmed: replies go back on the command topic by default
TOPIC_PREFIX = "ME193/"             # confirmed: replies only under this prefix
STATUS_PERIOD_S = 5.0               # retained heartbeat
KEEPALIVE_S = 10                    # a silent dead link is detected after ~1.5x this (then: estop)

# ---------- the gate (untrusted input from a public broker) ----------
MAX_MSG_BYTES = 280
RATE_BURST = 2                      # token bucket: up to 2 commands at once...
RATE_REFILL_S = 3.0                 # ...then one more every 3 s
QUEUE_MAX = 2                       # commands waiting behind the running one
DUPLICATE_WINDOW_S = 10.0           # the same text again within this window is ignored
STATUS_MIN_INTERVAL_S = 0.5         # on-demand /status answers at most this often
ECHO_WINDOW_S = 30.0                # our own publications are ignored if they come back

# ---------- skills ----------
MATRIX_TEXT_MAX = 64
SCROLL_MS_MIN, SCROLL_MS_MAX, SCROLL_MS_DEFAULT = 40, 300, 90
FLASH_TIMES_MIN, FLASH_TIMES_MAX, FLASH_TIMES_DEFAULT = 1, 10, 3
FLASH_MS_MIN, FLASH_MS_MAX, FLASH_MS_DEFAULT = 150, 1000, 400
COUNTDOWN_MAX_S = 60
COUNTDOWN_END_MAX = 20
COUNTDOWN_END_DEFAULT = "GO"
MATRIX_WAIT_CAP_S = 15.0            # never block a plan longer than this on one scroll pass
WAIT_MAX_S = 10.0
REPLY_MSG_MAX = 128
DEFAULT_REPLY_MSG = "done"           # sent when a command asks for a reply but gives no message
TOPIC_MAX_LEN = 64
TOPIC_MAX_LEVELS = 5
PLAN_MAX_STEPS = 6
PLAN_MAX_S = 90.0                   # a 60 s countdown plus a few other steps
REPLIES_PER_PLAN = 2
REPLIES_PER_MIN = 20                # = the command rate limit (1 per 3 s), so only the spam cap, not normal use, hits it

# ---------- the model (Stage 3) ----------
PLANNER = "llm"                     # "llm" or "keyword"
LLM_URL = "http://llamacpp-models-runner:9999"   # the arduino:llm brick's llama-server (verified on the board)
LLM_MODEL = "Qwen3.5-0.8B-Q4_0"
LLM_MAX_TOKENS = 160
LLM_TIMEOUT_S = 150                 # one command: ~10 s when the prompt is cached, but a cache miss re-processes
                                    # ~900 tokens (~95 s); a shorter timeout makes misses cascade (Stage 4 bench)
LLM_START_TIMEOUT_S = 600           # how long warmup waits for the server to appear
LLM_WARMUP_TIMEOUT_S = 300          # the first request loads the model and processes the whole prompt (~75 s)
LLM_WARMUP_TRIES = 3
LLM_WARMUP_MANIFEST_WAIT_S = 15     # warmup waits this long for the robot's retained manifest

# ---------- weather (Open-Meteo, no API key; the location is fixed here, never chosen by the model) ----------
WEATHER_PLACE = "Medford"
WEATHER_LAT, WEATHER_LON = 42.4075, -71.1190     # Tufts University
WEATHER_UNIT = "F"                  # "F" or "C"
WEATHER_TIMEOUT_S = 5
WEATHER_CACHE_S = 600               # at most one request every 10 minutes

# ---------- Bridge ----------
BRIDGE_TIMEOUT_S = 2

# ---------- the robot (Stage 4; CONTRACT.md v0.1) ----------
ROBOT_BASE = f"ME193/q/{BASE_NAME}/robot"
ROBOT_SKILL_TOPIC = f"{ROBOT_BASE}/skill"
ROBOT_ACK_TOPIC = f"{ROBOT_BASE}/ack"
ROBOT_HEARTBEAT_TOPIC = f"{ROBOT_BASE}/heartbeat"
ROBOT_BRAIN_HEARTBEAT_TOPIC = f"{ROBOT_BASE}/brain_heartbeat"
ROBOT_MANIFEST_TOPIC = f"{ROBOT_BASE}/skills"
ROBOT_ESTOP_TOPIC = f"{ROBOT_BASE}/estop"
ROBOT_TELEMETRY_TOPIC = f"{ROBOT_BASE}/telemetry"
ROBOT_KEY_FILE = "secrets/robot_key"   # relative to the python/ folder; or set ROBOT_KEY. Never committed.
BRAIN_HEARTBEAT_S = 1.0
ROBOT_HB_STALE_S = 3.0              # no robot heartbeat for this long: link "stale", nothing new starts
ROBOT_HB_DOWN_S = 10.0              # ...for this long: link "down"
ROBOT_ACCEPT_TIMEOUT_S = 3.0        # sent -> accepted
ROBOT_START_TIMEOUT_S = 3.0         # accepted -> started
ROBOT_DONE_MARGIN_S = 5.0           # started -> done: the skill's max_duration_s plus this
ROBOT_CLOCK_MAX_OFFSET_S = 5.0      # the Pi rejects ts more than 10 s off (v0.2); refuse well before that
ROBOT_PLAN_MAX_S = 180.0            # the sum of the robot steps' max_duration_s in one plan (raised from 90 s, 2026-12-07)
TELEMETRY_MAX_AGE_S = 3.0
EXTRA_SKILLS = True                 # matrix_flash, countdown, board_info, weather (demo features)
MAX_PAYLOAD_BYTES = 2048            # contract: every payload
# manifest sanity limits (it arrives unsigned on a public topic)
MANIFEST_MAX_SKILLS = 12            # CONTRACT v0.2 (D4)
MANIFEST_MAX_ARGS = 4
MANIFEST_MAX_ENUM = 8
MANIFEST_DESC_MAX = 100
MANIFEST_MAX_DURATION_S = 60
RESUME_MIN_INTERVAL_S = 2.0         # "resume" (gate fast path) at most this often
