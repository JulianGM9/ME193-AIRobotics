# Prompt for the Pi's Claude Code: add a `wave` skill

Paste everything below the line into the Pi session.

---

Please add a new motion skill, `wave`, to rocky. The robot lifts one leg, waves it, and puts it
back down. Follow CONTRACT v0.2 (CONTRACT.md) exactly, the same way `stand` and `sit` already
work. The UNO Q side needs no code change: it reads the manifest and starts planning with `wave`
as soon as it appears there.

## Manifest entry

Add this to `robot/skills`, then bump the manifest `version` (for example to 0.3.0) and republish
it (retained):

```json
{"name": "wave",
 "description": "Lift one leg and wave it, then put it down (stands up first if sitting)",
 "args": {"leg":   {"type": "enum", "values": ["<your leg names>"], "default": "<the front leg>"},
          "times": {"type": "int", "min": 1, "max": 5, "default": 2}},
 "max_duration_s": 15,
 "motion": true}
```

**Leg names**
- Use the names that make sense for rocky's 5 legs, under the contract limits: at most 8 values,
  each matching `[a-z0-9_]{1,16}`.
- Choose words a person would say, for example `front`, `front_left`, `front_right`,
  `back_left`, `back_right`. The LLM matches them against the user's words, and accepts
  `front_left` only if the command says "front left".
- Keep a `default` leg (the one easiest to wave without tipping), so that a plain "wave" works.

**Other fields**
- `times` is how many back-and-forth waves to do.
- The description must stay at most 100 characters. Keep it in plain words: the LLM reads it to
  decide when to use the skill.
- Set `max_duration_s` to the real worst case: 5 waves, plus standing up first if the robot is
  sitting, plus lifting and lowering. Measure it; it must be at most 60.

## Behaviour

1. **Shift weight first.** If the robot is sitting, stand up first as part of this skill. Then
   shift its weight onto the other 4 legs so it stays stable on them, lift the chosen leg, wave
   it `times` times, put it down, and return to the normal standing pose.
2. **Validate like every other skill:** signature, `ts`, id, and arg ranges. Out-of-range or
   unknown values get `rejected: bad_args`.
3. **Ack sequence:**
   - send `accepted`, then `started` carrying `max_duration_s`, then `done`;
   - `done` carries `result`: `{"leg": ..., "times": ..., "moved": bool, "duration_s": ...}`;
   - set `"moved": false` in dry run, like `stand`/`sit`.
4. **Stops mid-wave follow the contract:**
   - on estop, freeze and hold (never go limp), then ack `stopped` with reason `estop`;
   - a `stop` skill or brain loss is handled the same, unlatched.
   - Plan the lift so that freezing at any point leaves the robot standing on 4 legs.
5. **Test in dry run first:** check the manifest, the acks and the `result`. Only then try it with
   the motors, with someone's hand on the estop.

## When it's done, report back

- the exact manifest entry, with the leg names and real `max_duration_s`;
- how long a 2-wave and a 5-wave take;
- anything that didn't fit the contract.
