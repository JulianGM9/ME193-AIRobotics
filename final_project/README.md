# Rocky: an Offline AI That Commands a Walking Robot

ME193 final project. Tell a five-legged robot what to do in plain English, typed or spoken.
A small AI model running **on an Arduino UNO Q, fully offline** turns the request into a plan.
Every step of the plan is checked against safety rules, and then the board carries it out: it shows
text on its LED matrix, replies over MQTT, and sends signed motion commands to the robot,
**"rocky"**, which runs on a Raspberry Pi.

![Rocky Control Center](docs/figures/ui_done.png)
*The laptop control app after a command has run. (Simulated screenshot with illustrative messages,
not a recording of a live run.)*

## The problem and the goal

Robots usually understand only exact, pre-programmed commands: press this button to sit, run that
script to walk. Language models understand everyday speech, but they normally run in the cloud and
can make mistakes, and a mistake is dangerous when the model is moving a real machine.

The goal was a robot that **anyone can direct in their own words**, and that is:
- **private:** the language model runs on the board, with no cloud service;
- **safe:** the model never drives the motors directly, and everything it plans is checked first;
- **cheap:** it runs on a low-cost board with 2 GB of RAM.

## How it works

```
 ┌──────────────────────┐      MQTT        ┌───────────────────────────────┐     MQTT, signed     ┌──────────────────┐
 │ Laptop               │ ───────────────▶ │ Arduino UNO Q                 │ ───────────────────▶ │ Raspberry Pi     │
 │ Rocky Control Center │  command text    │ 1. AI model plans the steps   │  robot skills        │ "rocky"          │
 │ (type or speak)      │ ◀─────────────── │ 2. validator checks the plan  │ ◀─────────────────── │ 5 legs, servos   │
 │                      │  status, replies │ 3. runs it step by step       │  acks, heartbeat,    │                  │
 └──────────────────────┘                  │    LED matrix (MCU)           │  skill list          │                  │
                                           └───────────────────────────────┘                      └──────────────────┘
                         all over the public broker test.mosquitto.org, under the topics ME193/q/Julian/...
```

What happens to one command, for example `stand up, wave leg 1 three times, then reply "hello"`:

1. **Send.** The laptop app publishes the text to `ME193/q/Julian/cmd`. Spoken commands are first
   transcribed on the laptop with Whisper, also offline.
2. **Plan.** On the UNO Q, the language model (Qwen3.5-0.8B, 4-bit, running in llama.cpp) reads the
   command and a list of every available skill with a plain-English description of each. It writes a
   JSON plan, for example `stand` → `wave(leg=1, shakes=3)` → `mqtt_reply("hello")`. A JSON grammar
   forces the output to be a well-formed plan, so it can never come out as broken text.
3. **Check.** A validator reviews the whole plan before anything runs:
   - every skill must exist, and its settings must be in range;
   - any text shown or sent must come from the command;
   - every leg or direction must actually be named in the command;
   - no part of the request may be dropped;
   - the plan must stay within the step and time limits.

   If one step fails, **the whole plan is refused** with a reason. Nothing ever runs from a
   half-valid plan.
4. **Run.** The board runs the steps in order:
   - board skills run on the board itself: the LED matrix (through the board's microcontroller),
     MQTT replies, the weather and the board's own facts;
   - robot skills are signed with HMAC-SHA256 and published to the Pi, which acknowledges each one as
     it is accepted, started and done.
5. **Watch.** The board publishes its status after each step, and the laptop app shows progress live.

### Skills

| Board (UNO Q) | Robot (rocky, read from the Pi's skill list) |
|---|---|
| `matrix_text`, `matrix_flash`, `countdown`, `matrix_clear` | `stand`, `sit` |
| `mqtt_reply`, `get_status`, `board_info`, `weather` | `walk` (toward leg 1–5, 1–10 steps) |
| `wait`, `stop`, `robot_imu` (the robot's tilt sensor) | `wave` (leg 1–5, 1–5 shakes), `claw` (open / close) |
| | `get_state`, `read_imu` |

The robot **describes its own abilities**. When the Pi connects, it publishes its skill list, and the
planner uses whatever is there. Adding a new move, such as `wave`, needs no change on the UNO Q.

### Safety

- The language model only **proposes** a plan. Code with fixed rules decides whether it runs.
- Robot settings that are out of range are **refused, never quietly adjusted**.
- Every robot command is **signed**, so the robot ignores anything that doesn't come from the board.
  The shared key is never committed or sent over MQTT.
- The board sends the robot a signed **heartbeat** every second. If the robot is moving and gets no
  heartbeat for 3 s, it stops on its own.
- An **emergency stop** (the GUI's STOP ROBOT button, or saying "stop") freezes the robot in place and
  stays in effect until someone resumes it.
- Plans are limited to 6 steps and 3 minutes of robot motion. Commands are rate-limited and
  size-limited.

The full message format and the rules both sides follow are in [CONTRACT.md](CONTRACT.md).

## Choosing the model

Five quantized models were benchmarked on the UNO Q itself:

| Model | Correct | Median time per command | Peak RAM |
|---|---|---|---|
| Qwen2.5-0.5B (Q4_0) | 5/21 | 5.2 s | 0.54 GB |
| Gemma-3-1B (Q4_0) | 7/21 | 9.9 s | 1.05 GB |
| **Qwen3.5-0.8B (Q4_0)** | **14/21 → 16/22 with grammar** | **10.3 s** | **1.2 GB** |
| Qwen2.5-1.5B (Q4_0) | 16/21 → 17/22 with grammar | 14.5 s | 1.3 GB |

Qwen3.5-0.8B had the best accuracy for its speed, and the JSON grammar removed its main weakness,
broken output. The 1.5B model's one extra correct answer cost about 40% more time on every command.
In the end-to-end robot benchmark the chosen setup planned **22 of 24 commands correctly with no
unsafe plans**, with a median planning time of about 7 s.

Charts: [docs/figures/model_tradeoff.png](docs/figures/model_tradeoff.png),
[docs/figures/model_outcomes.png](docs/figures/model_outcomes.png).
Full measurements: [docs/MEASUREMENTS.md](docs/MEASUREMENTS.md).

## The control app

`tools/gui.py` is **Rocky Control Center**, a desktop app (PyQt6) for people who have never seen the
project. Its sections:
- **status cards** for MQTT, the UNO Q, the AI model (including warm-up progress) and the robot;
- a **chat**;
- a live **"What it's doing"** view of each command's stages and plan steps;
- a mirror of the board's **LED matrix**;
- a **skills browser** with descriptions;
- **push-to-talk voice** input;
- a collapsible **MQTT log**;
- an always-visible **STOP ROBOT** button.

`tools/chat.py` is the simpler terminal version.

## Repository layout

| Path | What |
|---|---|
| [`board/llmagent/`](board/llmagent/) | The UNO Q app: `python/agent/` (planner, prompt, validator, skills, robot link, signing) and `sketch/` (the microcontroller's LED matrix code) |
| [`tools/`](tools/) | Laptop programs: `gui.py`, `chat.py`, `voice.py`, `mq.py` (MQTT test client), `mock_robot.py`, and the benchmarking scripts |
| [`robot_pi/`](robot_pi/) | The Raspberry Pi's robot code: servo driver and gaits (`pentapod/`), the MQTT skill server (`skillserver/`), calibration tools. See its [README](robot_pi/README.md) |
| [`tests/`](tests/) | Offline tests (`pytest`) and the benchmark command sets |
| [`results/`](results/) | Raw benchmark results for each stage |
| [`docs/`](docs/) | Measurements, figures, and the prompts handed to the Pi side |
| [`CONTRACT.md`](CONTRACT.md) | The MQTT contract between the board and the robot |
| [`PLAN.md`](PLAN.md), [`PLAN_ROBOT.md`](PLAN_ROBOT.md) | Design plans and decisions |
| [`scripts/deploy.sh`](scripts/deploy.sh) | Copies the app to the UNO Q and starts it |

## Running it

```bash
# 1. Deploy to the UNO Q (USB, via adb). The first start takes about 2 minutes while the model loads.
bash scripts/deploy.sh

# 2. Open the control app on the laptop
python tools/gui.py              # or: python tools/chat.py --voice

# 3. Tests (no hardware needed)
python -m pytest -q tests
```

The robot side needs the shared signing key on both the board
(`board/llmagent/python/secrets/robot_key`, git-ignored) and the Pi. To test without the real robot,
run `bash scripts/deploy.sh --test` together with `tools/mock_robot.py`. Both then use the separate
test topics `ME193/q/Julian-test`.

## Credits

Built for ME193 at Tufts, with Claude (Anthropic) as a coding partner.
