# Proposed SHARED CONTRACT v0.2 (Pi side → UNO Q side, for agreement)

Adds message formats to v0.1 (which defines topics only). The Pi side is implemented
against this proposal and tested end to end on `test.mosquitto.org`. Nothing is final
until both sides agree.

## Broker
`test.mosquitto.org`. Pi: TCP 1883 (falls back to WebSocket 8080). UNO Q: WebSocket 8080.
The broker is public, so **every message is untrusted**. The HMAC signature is the only
protection.

## Topics (prefix `ME193/q/Julian/`)

| Topic | From → to | QoS | Retained | Signed |
|---|---|---|---|---|
| `robot/skill` | UNO Q → Pi | 1 | no | **yes** |
| `robot/ack` | Pi → UNO Q | 1 | no | no |
| `robot/heartbeat` | Pi → all, every 1 s; last-will `{"state":"offline"}` | 0 | yes | no |
| `robot/skills` | Pi → all (manifest) | 1 | yes | no |
| `robot/brain_heartbeat` | **NEW** UNO Q → Pi, every 1 s | 0 | no | **yes** |
| `robot/telemetry` | **NEW** Pi → all, ~10 Hz (only when an IMU is fitted) | 0 | no | no |
| `robot/estop` | anyone → Pi | 1 | no | **no**: anyone can always stop it |

**The UNO Q must not publish on `robot/skills`, `robot/heartbeat` or `robot/ack`.**
Those belong to the Pi. The Pi republishes its manifest if anything overwrites it.

## Signing (skill and brain_heartbeat)

```json
{"body": "<JSON text>", "sig": "<lowercase hex HMAC-SHA256(key, UTF-8 bytes of body)>"}
```
`body` is a **string**. The signature covers its exact bytes, so nobody has to
reproduce the other side's JSON formatting. Python reference:

```python
import hmac, hashlib, json, time, secrets
key = open("skill_hmac.key").read().strip().encode()
body = json.dumps({"id": secrets.token_hex(8), "ts": time.time(),
                   "skill": "get_state", "args": {}}, separators=(",", ":"))
payload = json.dumps({"body": body,
                      "sig": hmac.new(key, body.encode(), hashlib.sha256).hexdigest()})
```
- Key: 64 hex characters in a file, the same on both devices. Copied privately, never sent over MQTT.
- **Skill body:** exactly `id` (unique string, 1–64 chars), `ts` (Unix seconds, float),
  `skill`, `args` (object). Any other field is rejected.
- **Brain heartbeat body:** `{"ts": <unix s>, ...}`. Extra fields are allowed and ignored.
- `ts` must be within **±5 s** of the Pi's clock. The Pi is NTP-synced; the UNO Q must be too.
- An `id` is accepted only once (the Pi remembers ids for 10 min).

## Acks (`robot/ack`)

```json
{"id": "...", "skill": "walk", "status": "accepted|started|done|error", "ts": 1765...,
 "code": "...", "detail": "...",          // error only
 "result": {...},                          // done only
 "pi_ms": 1.1,                             // accepted only: Pi processing time
 "duration_s": 12.3, "max_duration_s": 64} // final ack of motion skills
```
A valid skill gets `accepted` → `started` → `done` or `error`. A rejected message gets a
single `error`. `id` is `null` if it couldn't be read from the message.

### Error codes
| Code | Meaning |
|---|---|
| `bad_format` | not JSON, wrong fields or types, too big (max 4096 bytes) |
| `bad_sig` | missing or wrong signature |
| `expired` | `ts` more than 5 s from the Pi's clock |
| `replay` | `id` already used |
| `unknown_skill` | not in the manifest |
| `bad_args` | missing, unknown, wrong type or out of range |
| `busy` | another motion skill is running |
| `estopped` | e-stop latched: send `resume` |
| `fault` | internal or servo-bus fault: send `resume` after fixing |
| `wrong_state` | e.g. `resume` when nothing is stopped |
| `wrong_pose` | the skill can't start from the current pose |
| `brain_offline` | no valid brain heartbeat for 3 s |
| `low_voltage`, `over_voltage`, `too_hot` | power or temperature outside limits |
| `unsafe` | a joint target would leave its calibrated range, or balance margin is too small |
| `no_imu` | IMU skill but no IMU detected |
| `still_unsafe` | `resume` refused (e.g. robot still tilted) |
| `stop`, `estop`, `tilt`, `disconnected` | the running skill was stopped by this cause |

## Heartbeat (`robot/heartbeat`)
```json
{"ts":..., "state":"idle|executing|stopped|estopped|fault|offline", "reason":"",
 "pose":"stand|sit|zero|limp|unknown", "skill_id":null, "skill":null,
 "brain_online":true, "servo_v_min":7.7, "servo_v_max":7.7, "servo_temp_max":31,
 "pi_undervolt":false, "imu":false, "tilt":null, "dry_run":false, "uptime_s":120}
```

## Manifest (`robot/skills`, retained)
```json
{"version":"0.2", "robot":{"name":"rocky","legs":5,"dry_run":false,"imu":null},
 "skills":{"<name>":{"description":"...", "args":{"<arg>":{"type":"int|number|enum|bool",
   "min":1,"max":10,"values":[...],"default":...}}, "starts_from":["stand"],
   "ends_in":"stand", "max_duration_s":64, "motion":true}}}
```
Generate the LLM grammar from this message. It only lists skills that are implemented
right now. Motion skills (stand, sit, walk, ...) appear once the hardware is ready.

## Behaviour
- **One motion skill at a time.** Wait for its `done`/`error` before sending the next one.
  `get_state`, `read_imu`, `stop` and `resume` are answered at any time.
- `stop` = freeze and hold, no latch. The next motion skill continues normally.
- `estop` (topic) = freeze and hold, **latched** until a signed `resume`.
- No brain heartbeat for 3 s: a running skill is stopped (`brain_offline`), and new motion
  skills are refused until heartbeats return.
