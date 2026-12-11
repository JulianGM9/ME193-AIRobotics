"""The model's prompt: built from the catalog (local skills + the robot's manifest).

Order matters for speed. llama-server reuses the longest unchanged *prefix* of the last
request (prompt processing is only ~9 tok/s here), so:
  1. rules + the board's own skills     never change
  2. the robot section                  changes only when the manifest's version changes
  3. examples                           (chat turns, so they must come after the system text)
  4. the command
A new manifest re-processes sections 2-3 (~60% of the prompt), not the rules and board skills.
"""

import json

_TYPES = {"str": "text", "int": "integer", "float": "number"}


def _signature(skill):
    if not skill.args:
        return "{}"
    parts = []
    for name, a in skill.args.items():
        opt = "" if a.required else "?"
        if a.choices:
            parts.append(f'"{name}"{opt}: one of ' + "|".join(a.choices))
            continue
        lim = f" max {a.max_len} chars" if a.max_len else (f" {a.min:g}-{a.max:g}" if a.max is not None else "")
        parts.append(f'"{name}"{opt}: {_TYPES[a.type]}{lim}')
    return "{" + ", ".join(parts) + "}"


def _local_section(local):
    return (
        "You turn a command for a small robot board into a JSON plan. Reply with JSON only, no other text.\n"
        'Format: {"steps": [{"skill": NAME, "args": {...}}, ...]}\n'
        "Board skills (args marked ? are optional):\n"
        + "\n".join(f"- {s.name} {_signature(s)}: {s.desc}" for s in local.values())
        + "\nRules:\n"
        "1. Copy quoted text exactly, without the quote marks.\n"
        "2. Keep the steps in the order the command wants them done.\n"
        '3. Only give "topic" if the command names a topic.\n'
        '4. If the command asks for anything these skills cannot do, reply {"steps": []}.\n'
        "5. Robot skills make the robot move. Use them only when the command asks the robot to act, "
        "and copy numbers from the command exactly, even if they are outside the range shown."
    )


def _robot_section(catalog):
    if not catalog.has_robot and catalog.manifest_version:
        return ('\nRobot skills: none yet (the robot is connected but has no movement skills). '
                'If the command asks the robot to move, reply {"steps": []}.')
    if not catalog.has_robot:
        return '\nRobot skills: none (no robot is connected). If the command asks the robot to move, reply {"steps": []}.'
    return ("\nRobot skills (the robot runs these; every arg is required):\n"
            + "\n".join(f"- {s.name} {_signature(s)}: {s.desc}" for s in catalog.robot.values()))


LOCAL_EXAMPLES = [
    ('Show "Go" on the matrix and then reply "started"',
     {"steps": [{"skill": "matrix_text", "args": {"text": "Go"}},
                {"skill": "mqtt_reply", "args": {"msg": "started"}}]}),
    ("Clear the display, wait 2 seconds and send your status to topic ME193/q/Julian/log",
     {"steps": [{"skill": "matrix_clear", "args": {}}, {"skill": "wait", "args": {"seconds": 2}},
                {"skill": "get_status", "args": {"topic": "ME193/q/Julian/log"}}]}),
    ("What's your IP address? Send it to me",
     {"steps": [{"skill": "board_info", "args": {"item": "ip", "output": "reply"}}]}),
    ('Count down from 5 then reply "done"',
     {"steps": [{"skill": "countdown", "args": {"seconds": 5}},
                {"skill": "mqtt_reply", "args": {"msg": "done"}}]}),
    ("Delete all files on the board",
     {"steps": []}),
]

# Robot examples: used only when the manifest has these skills with these argument values
# (so the model never sees an example for a skill the robot doesn't have). Add examples
# here for the real Pi's skills once its manifest is known.
ROBOT_EXAMPLES = [
    ('Stand up, wait 2 seconds, then reply "up"',     # a chain: small models stop after the first step otherwise
     {"steps": [{"skill": "stand", "args": {}}, {"skill": "wait", "args": {"seconds": 2}},
                {"skill": "mqtt_reply", "args": {"msg": "up"}}]}),
    ("Sit",                                      # a bare one-word command: no reply was asked for
     {"steps": [{"skill": "sit", "args": {}}]}),
    ('Walk backward 2 steps slowly, then reply "back"',
     {"steps": [{"skill": "walk", "args": {"direction": "backward", "steps": 2, "speed": "slow"}},
                {"skill": "mqtt_reply", "args": {"msg": "back"}}]}),
    ("Wave your left leg 3 times",
     {"steps": [{"skill": "wave", "args": {"leg": "left", "times": 3}}]}),
    ("Say hi with a wave",                       # no leg named: the robot's default leg (any leg names)
     {"steps": [{"skill": "wave", "args": {}}]}),
    ("Climb the stairs",                         # a robot action it has no skill for: refuse
     {"steps": []}),
]


def _fits(plan, catalog):
    """True if every step of an example uses skills and values the catalog really has."""
    for step in plan["steps"]:
        s = catalog.get(step["skill"])
        if s is None:
            return False
        args = step["args"]
        if set(args) - set(s.args) or any(a.required and n not in args for n, a in s.args.items()):
            return False
        for n, v in args.items():
            a = s.args[n]
            if a.choices and v not in a.choices:
                return False
            if a.type in ("int", "float") and a.max is not None and not a.min <= v <= a.max:
                return False
    return True


def system_text(catalog):
    return _local_section(catalog.local) + _robot_section(catalog)


def examples(catalog):
    local = [(c, p) for c, p in LOCAL_EXAMPLES if _fits(p, catalog)]
    robot = [(c, p) for c, p in ROBOT_EXAMPLES if catalog.has_robot and _fits(p, catalog)]
    if not any(p["steps"] for c, p in robot):
        robot = []                                # no fitting robot example: skip the refusal one too
    return local + robot


def messages(command, catalog=None):
    """Chat messages for one command: system prompt + examples + the command."""
    if catalog is None:
        from .catalog import Catalog
        catalog = Catalog()
    msgs = [{"role": "system", "content": system_text(catalog)}]
    for cmd, plan in examples(catalog):
        msgs.append({"role": "user", "content": cmd})
        msgs.append({"role": "assistant", "content": json.dumps(plan, separators=(",", ":"))})
    msgs.append({"role": "user", "content": command})
    return msgs
