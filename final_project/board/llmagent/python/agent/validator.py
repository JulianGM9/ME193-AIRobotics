"""Checks every plan before anything runs (PLAN.md D5 and section 3).

A plan is {"steps": [{"skill": name, "args": {...}}, ...]}. It is rejected as a whole if any
step is wrong, so nothing ever runs from a half-valid plan. Numbers are clamped into the
skill's limits; strings that are too long, unknown skills or arguments, bad topics, or text
that doesn't match what the command quoted are rejected.
"""

import re

WORD = r"(?<![a-z]){}(?![a-z])"

from . import config as cfg

QUOTE_RE = re.compile(r'"([^"]*)"|“([^”]*)”|\'([^\']*)\'')
LOCAL_WORDS = {"", "here", "local", "home", "my location", "current location", "this location", "outside"}
TOPIC_RE = re.compile(r"^[A-Za-z0-9_\-/]+$")


class PlanError(ValueError):
    pass


class InventedTopic(Exception):
    """A well-formed ME193/ topic the command never mentioned (the model made it up)."""


def quoted_strings(command):
    """Every quoted string in the command, in order ("…", “…” or '…')."""
    return [next(g for g in m.groups() if g is not None) for m in QUOTE_RE.finditer(command)]


def matrix_safe(text):
    """Printable ASCII only (what the MCU font has); anything else becomes '?'."""
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in text)


def resolve_topic(topic, command):
    """The topic a reply may go to, or PlanError. Policy:
    - empty/omitted -> the default reply topic (the command topic);
    - our own bare name ("Julian") -> the default reply topic;
    - otherwise it must start with ME193/, use [A-Za-z0-9_-/], have no wildcards, be short,
      and appear word for word in the command (so the model can't invent one).
    """
    t = (topic or "").strip().strip("\"'“”")
    if not t or t == cfg.DEFAULT_REPLY_TOPIC:
        return cfg.DEFAULT_REPLY_TOPIC
    if t.lower() == cfg.NAME.lower():
        return cfg.DEFAULT_REPLY_TOPIC
    if len(t) > cfg.TOPIC_MAX_LEN or not TOPIC_RE.match(t) or t.count("/") >= cfg.TOPIC_MAX_LEVELS:
        raise PlanError(f"topic not allowed: {t[:40]!r}")
    if not t.startswith(cfg.TOPIC_PREFIX) or "//" in t or t.endswith("/"):
        raise PlanError(f"topic must start with {cfg.TOPIC_PREFIX}: {t[:40]!r}")
    if t == cfg.ROBOT_BASE or t.startswith(cfg.ROBOT_BASE + "/"):
        raise PlanError("replies may not go to the robot's topics")
    if t not in command:
        raise InventedTopic(t)
    return t


def grounded(value, command, quotes):
    """True if the text came from the command: one of its quoted strings, or a word-for-word
    (case-insensitive) part of it. Stops a planner from inventing what gets shown or sent."""
    return value in quotes or (value.strip() != "" and value.lower() in command.lower())


def _check_args(skill, args):
    if not isinstance(args, dict):
        raise PlanError(f"{skill.name}: args must be an object")
    unknown = set(args) - set(skill.args)
    if unknown:
        raise PlanError(f"{skill.name}: unknown argument(s) {sorted(unknown)}")
    out = {}
    for name, spec in skill.args.items():
        if name not in args or args[name] is None:
            if spec.required:
                raise PlanError(f"{skill.name}: missing {name}")
            out[name] = spec.default
            continue
        v = args[name]
        if spec.type == "str":
            if not isinstance(v, str):
                raise PlanError(f"{skill.name}.{name} must be text")
            if spec.choices and v not in spec.choices:
                raise PlanError(f"{skill.name}.{name} must be one of {list(spec.choices)}")
            if spec.max_len is not None and len(v) > spec.max_len:
                raise PlanError(f"{skill.name}.{name} longer than {spec.max_len} characters")
        else:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise PlanError(f"{skill.name}.{name} must be a number")
            if spec.strict:                     # robot args: out of range is refused, never clamped
                if not spec.min <= v <= spec.max:
                    raise PlanError(f"{skill.name} {name} must be {spec.min:g}-{spec.max:g} (asked for {v:g})")
                if spec.type == "int" and v != int(v):
                    raise PlanError(f"{skill.name} {name} must be a whole number")
                out[name] = int(v) if spec.type == "int" else float(v)
                continue
            v = float(v)
            if spec.min is not None:
                v = max(spec.min, v)
            if spec.max is not None:
                v = min(spec.max, v)
            v = int(round(v)) if spec.type == "int" else round(v, 2)
        out[name] = v
    return out


def _ground_robot_enums(skill, given, args, command):
    """A robot enum arg with no default must be named in the command. Under the grammar the model
    has to pick one of the values, so "walk sideways" became "forward" and the robot walked (Stage 4
    bench #19). A value counts as named if the command contains it or its first 4 letters
    ("back" for backward). Args with a default may be left out; the default is then used."""
    words = command.lower()
    for name, spec in skill.args.items():
        if not spec.choices or spec.default is not None and name not in given:
            continue
        v = str(args.get(name))
        v = v.lower()
        if v in words or v.replace("_", " ") in words:
            continue
        if "_" not in v and v[:4] in words:      # "back" for backward; not "fron" for front_left
            continue
        if spec.default is not None and v == spec.default:
            continue
        raise PlanError(f"{skill.name} {name} {v!r} is not what the command asked for "
                        f"(choose one of {'/'.join(spec.choices)})")


def _check_complete(steps, command, catalog):
    """The command names a robot skill the plan left out ("stand, wait 5 seconds, then sit" planned
    as just stand): refuse rather than run half of it without saying so."""
    text = command.lower()
    planned = {s["skill"] for s in steps}
    for name in catalog.robot:
        word = name.replace("_", " ")
        if name not in planned and re.search(WORD.format(re.escape(word)), text):
            raise PlanError(f"the plan left out '{name}' that the command asks for; try rephrasing "
                            f"(e.g. one action per sentence)")


def validate(plan, command, catalog=None):
    """(clean plan, notes) or PlanError. `command` is the raw text the plan came from;
    `catalog` is the snapshot the plan was made with (default: the board's own skills only)."""
    if catalog is None:
        from .catalog import Catalog
        catalog = Catalog()
    if not isinstance(plan, dict) or set(plan) != {"steps"} or not isinstance(plan["steps"], list):
        raise PlanError('plan must be {"steps": [...]}')
    steps = plan["steps"]
    if not steps:
        raise PlanError("refused: no skill can do that"
                        + ("" if catalog.has_robot else
                           " (the robot has no movement skills yet)" if catalog.manifest_version else
                           " (no robot connected, so robot actions are unavailable)"))
    if len(steps) > cfg.PLAN_MAX_STEPS:
        raise PlanError(f"plan has more than {cfg.PLAN_MAX_STEPS} steps")
    quotes = quoted_strings(command)
    clean, notes, replies, waited, robot_s = [], [], 0, 0.0, 0.0
    for i, step in enumerate(steps):
        if not isinstance(step, dict) or set(step) - {"skill", "args"}:
            raise PlanError(f"step {i + 1} is malformed")
        skill = catalog.get(step.get("skill"))
        if skill is None:
            raise PlanError(f"step {i + 1}: unknown skill {str(step.get('skill'))[:30]!r}")
        args = _check_args(skill, step.get("args", {}))
        if skill.name in ("matrix_text", "matrix_flash"):
            if not grounded(args["text"], command, quotes):
                raise PlanError(f"matrix text {args['text']!r} is not in the command")
            safe = matrix_safe(args["text"])
            if safe != args["text"]:
                notes.append("non-ASCII characters shown as '?'")
            args["text"] = safe
        if skill.name == "countdown":
            if args["end_text"] != cfg.COUNTDOWN_END_DEFAULT and args["end_text"] not in quotes:
                notes.append(f"ignored countdown text {args['end_text']!r} (not quoted in the command)")
                args["end_text"] = cfg.COUNTDOWN_END_DEFAULT
            args["end_text"] = matrix_safe(args["end_text"])
        if skill.name == "mqtt_reply" and args["msg"] != cfg.DEFAULT_REPLY_MSG \
                and not grounded(args["msg"], command, quotes):
            # The model copies reply text from the prompt examples (e.g. "sitting" for a bare
            # "sit"). Don't throw away a good plan for that: send the plain default instead, so
            # it still can't publish words the user never wrote.
            notes.append(f"replaced reply {args['msg'][:30]!r} (not in the command) with {cfg.DEFAULT_REPLY_MSG!r}")
            args["msg"] = cfg.DEFAULT_REPLY_MSG
        if skill.name == "weather" and str(args.get("place") or "").strip().lower() in LOCAL_WORDS:
            args["place"] = None                # "here" etc. = the board's own location
        if skill.name == "weather" and args.get("place"):
            if not grounded(args["place"], command, quotes):
                raise PlanError(f"place {args['place']!r} is not in the command")
        if skill.robot:
            _ground_robot_enums(skill, step.get("args") or {}, args, command)
        if "topic" in args:
            try:
                args["topic"] = resolve_topic(args["topic"], command)
            except InventedTopic as e:          # ignore it: reply on our own default topic instead
                notes.append(f"ignored topic {e.args[0]!r} (not in the command)")
                args["topic"] = cfg.DEFAULT_REPLY_TOPIC
        if skill.replies:
            replies += 1
        if skill.name == "wait":
            waited += args["seconds"]
        if skill.robot:
            robot_s += skill.max_duration_s
        clean.append({"skill": skill.name, "args": args})
    _check_complete(clean, command, catalog)
    if replies > cfg.REPLIES_PER_PLAN:
        raise PlanError(f"more than {cfg.REPLIES_PER_PLAN} replies in one plan")
    if waited > cfg.PLAN_MAX_S:
        raise PlanError(f"plan waits longer than {cfg.PLAN_MAX_S} s")
    if robot_s > cfg.ROBOT_PLAN_MAX_S:
        raise PlanError(f"robot steps could take up to {robot_s:g} s (limit {cfg.ROBOT_PLAN_MAX_S:g} s per plan)")
    return {"steps": clean}, notes
