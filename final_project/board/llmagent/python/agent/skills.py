"""The skill registry: the only things a plan can ask the board to do.

Each skill declares its arguments (type, limits, default) and a one-line description.
The same declaration is used three ways:
  - validator.py checks and clamps every plan against it (Stage 1 onwards);
  - Stage 3 turns it into the JSON schema that constrains the model's output;
  - Stage 2/3 put the descriptions in the model's prompt.
A skill's `run` gets already-validated arguments and a Context; it never sees raw text.
"""

from dataclasses import dataclass, field

from . import boardinfo
from . import weather
from . import config as cfg


@dataclass
class Arg:
    type: str                   # "str" | "int" | "float"
    desc: str
    required: bool = False
    default: object = None
    min: float = None           # numbers: clamped into [min, max]
    max: float = None
    max_len: int = None         # strings: longer values are rejected (see validator)
    choices: tuple = None       # strings: must be one of these (enforced by the grammar and the validator)
    strict: bool = False        # numbers: out of [min, max] is rejected, not clamped (robot args)


@dataclass
class Skill:
    name: str
    desc: str
    args: dict = field(default_factory=dict)
    run: object = None          # run(ctx, args) -> str detail
    replies: bool = False       # counts toward REPLIES_PER_PLAN
    robot: bool = False         # runs on the Pi (from its manifest), not here
    max_duration_s: float = 0   # robot skills: the Pi's own upper bound for one run
    draws: bool = False         # writes to the LED matrix (then "DONE" isn't drawn over it)

    def json_schema(self):
        """This skill's step as a JSON schema (used for the Stage 3 grammar)."""
        props, required = {}, []
        for name, a in self.args.items():
            p = {"type": {"str": "string", "int": "integer", "float": "number"}[a.type]}
            if a.choices:
                p["enum"] = list(a.choices)
            elif a.max_len is not None:
                p["maxLength"] = a.max_len
            # strict (robot) ranges stay out of the grammar on purpose: under a "maximum" the model
            # turns "walk 50 steps" into 10 without saying so. The validator rejects it instead.
            if a.min is not None and not a.strict:
                p["minimum"] = a.min
            if a.max is not None and not a.strict:
                p["maximum"] = a.max
            props[name] = p
            if a.required:
                required.append(name)
        return {"type": "object", "additionalProperties": False, "required": ["skill", "args"],
                "properties": {"skill": {"const": self.name},
                               "args": {"type": "object", "additionalProperties": False,
                                        "properties": props, "required": required}}}


# ---------- skill bodies (args are already validated) ----------

def _matrix_text(ctx, a):
    ms = int(ctx.bridge("matrix_text", a["text"], a["speed_ms"]))
    # the MCU scrolls on its own; wait one full pass so "then ..." happens after it was readable
    ctx.sleep(min(ms / 1000.0, cfg.MATRIX_WAIT_CAP_S))
    return f"shown ({ms} ms per pass)"


def _matrix_flash(ctx, a):
    ms = int(ctx.bridge("matrix_flash", a["text"], a["times"], a["interval_ms"]))
    ctx.sleep(min(ms / 1000.0, cfg.MATRIX_WAIT_CAP_S))
    return f"flashed {a['times']} times"


def _board_info(ctx, a):
    value = boardinfo.read(a["item"], ctx.agent)
    done = []
    if a["output"] in ("matrix", "both"):
        ms = int(ctx.bridge("matrix_text", boardinfo.matrix_safe(value), cfg.SCROLL_MS_DEFAULT))
        ctx.sleep(min(ms / 1000.0, cfg.MATRIX_WAIT_CAP_S))
        done.append("shown")
    if a["output"] in ("reply", "both"):
        ctx.publish(a["topic"], f"{a['item']}: {value}")
        done.append(f"sent to {a['topic']}")
    return f"{a['item']} = {value} ({', '.join(done)})"


def _weather(ctx, a):
    text = weather.current(a.get("place") or None)
    done = []
    if a["output"] in ("matrix", "both"):
        ms = int(ctx.bridge("matrix_text", boardinfo.matrix_safe(text), cfg.SCROLL_MS_DEFAULT))
        ctx.sleep(min(ms / 1000.0, cfg.MATRIX_WAIT_CAP_S))
        done.append("shown")
    if a["output"] in ("reply", "both"):
        ctx.publish(a["topic"], text)
        done.append(f"sent to {a['topic']}")
    return f"{text} ({', '.join(done)})"


def _countdown(ctx, a):
    ms = int(ctx.bridge("countdown", a["seconds"], a["end_text"]))
    ctx.sleep(ms / 1000.0)              # the next step happens when the countdown has finished
    return f"counted down {a['seconds']} s, then showed {a['end_text']!r}"


def _matrix_clear(ctx, a):
    ctx.bridge("matrix_clear")
    return "cleared"


def _mqtt_reply(ctx, a):
    ctx.publish(a["topic"], a["msg"])
    return f"sent to {a['topic']}"


def _get_status(ctx, a):
    ctx.publish_status(a["topic"])
    return f"status sent to {a['topic']}"


def _wait(ctx, a):
    ctx.sleep(a["seconds"])
    return f"waited {a['seconds']} s"


def _robot_imu(ctx, a):
    t = ctx.agent.robot.imu()           # the Pi's latest robot/telemetry; raises if missing or old
    text = f"yaw {t['yaw']:.0f} pitch {t['pitch']:.0f} roll {t['roll']:.0f}"
    done = []
    if a["output"] in ("matrix", "both"):
        ms = int(ctx.bridge("matrix_text", text, cfg.SCROLL_MS_DEFAULT))
        ctx.sleep(min(ms / 1000.0, cfg.MATRIX_WAIT_CAP_S))
        done.append("shown")
    if a["output"] in ("reply", "both"):
        ctx.publish(a["topic"], f"robot {text} (degrees; yaw relative to the robot's power-on)")
        done.append(f"sent to {a['topic']}")
    return f"{text} ({', '.join(done)})"


def _stop(ctx, a):
    ctx.estop("plan step")
    return "stopped"


_TOPIC = Arg("str", "MQTT topic to publish to; omit to reply on the command topic",
             default=cfg.DEFAULT_REPLY_TOPIC, max_len=cfg.TOPIC_MAX_LEN)

SKILLS = {s.name: s for s in [
    Skill("matrix_text", "Show text on the 8x13 LED matrix (scrolls if longer than 2 characters).",
          {"text": Arg("str", "the exact text to show", required=True, max_len=cfg.MATRIX_TEXT_MAX),
           "speed_ms": Arg("int", "milliseconds per scroll step", default=cfg.SCROLL_MS_DEFAULT,
                           min=cfg.SCROLL_MS_MIN, max=cfg.SCROLL_MS_MAX)},
          _matrix_text, draws=True),
    Skill("matrix_flash", "Blink text on and off on the LED matrix, then leave it showing.",
          {"text": Arg("str", "the exact text to flash", required=True, max_len=cfg.MATRIX_TEXT_MAX),
           "times": Arg("int", "how many times to blink", default=cfg.FLASH_TIMES_DEFAULT,
                        min=cfg.FLASH_TIMES_MIN, max=cfg.FLASH_TIMES_MAX),
           "interval_ms": Arg("int", "milliseconds on, then the same off", default=cfg.FLASH_MS_DEFAULT,
                              min=cfg.FLASH_MS_MIN, max=cfg.FLASH_MS_MAX)},
          _matrix_flash, draws=True),
    Skill("countdown", "Count down the seconds on the matrix (a timer), then flash end_text.",
          {"seconds": Arg("int", "how many seconds", required=True, min=1, max=cfg.COUNTDOWN_MAX_S),
           "end_text": Arg("str", "text to flash at zero, only if the command gives one",
                           default=cfg.COUNTDOWN_END_DEFAULT, max_len=cfg.COUNTDOWN_END_MAX)},
          _countdown, draws=True),
    Skill("matrix_clear", "Turn every LED on the matrix off.", {}, _matrix_clear),
    Skill("mqtt_reply", "Publish a message over MQTT.",
          {"topic": _TOPIC,
           "msg": Arg("str", "the exact message to send", required=True, max_len=cfg.REPLY_MSG_MAX)},
          _mqtt_reply, replies=True),
    Skill("board_info", "Look up a fact about the board itself and show it on the matrix and/or send it.",
          {"item": Arg("str", "which fact", required=True, choices=boardinfo.ITEMS),
           "output": Arg("str", "where it goes", default="matrix", choices=("matrix", "reply", "both")),
           "topic": _TOPIC},
          _board_info, replies=True),
    Skill("weather", "Get the current weather (here, or in a named city) from the internet and show it on the matrix and/or send it.",
          {"place": Arg("str", "only if the command names a city, e.g. Paris or Springfield, Illinois",
                        max_len=40),
           "output": Arg("str", "where it goes", default="matrix", choices=("matrix", "reply", "both")),
           "topic": _TOPIC},
          _weather, replies=True),
    Skill("robot_imu", "Read the robot's tilt sensor (yaw, pitch, roll in degrees) and show it on the matrix and/or send it.",
          {"output": Arg("str", "where it goes", default="matrix", choices=("matrix", "reply", "both")),
           "topic": _TOPIC},
          _robot_imu, replies=True),
    Skill("get_status", "Publish the board's status (uptime, state, last command and error).",
          {"topic": _TOPIC}, _get_status, replies=True),
    Skill("wait", "Pause before the next step.",
          {"seconds": Arg("float", "how long to wait", required=True, min=0, max=cfg.WAIT_MAX_S)},
          _wait),
    Skill("stop", "Stop everything immediately (motors off, matrix cleared).", {}, _stop),
]}


LOCAL_SKILLS = SKILLS                   # the board's own skills; robot skills come from the Pi's manifest (catalog.py)


def plan_json_schema(skills=None):
    """The whole plan as a JSON schema: {"steps": [one of the skills, ...]}."""
    skills = LOCAL_SKILLS if skills is None else skills
    return {"type": "object", "additionalProperties": False, "required": ["steps"],
            "properties": {"steps": {"type": "array", "minItems": 0, "maxItems": cfg.PLAN_MAX_STEPS,
                                     "items": {"oneOf": [s.json_schema() for s in skills.values()]}}}}
