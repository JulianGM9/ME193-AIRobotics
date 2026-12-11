# SHARED CONTRACT v0.2 (2026-12-04): the Pi team gets an identical copy

v0.2 = v0.1 plus the Pi side's as-built report, reconciled; decisions by Julian, 2026-12-04.
Neither side changes this on its own. Proposed changes go through Julian.
(v0.1 is quoted in docs/PI_HANDOFF_PROMPT.md; the reasoning is in docs/CONTRACT_v0.2_DRAFT.md.)

## Broker and topics
- Broker: test.mosquitto.org (ws port 8080, path /mqtt, or tcp 1883).
- **Real base:** `ME193/q/Julian`, used only by the real Pi and the real UNO Q.
- **Test base:** `ME193/q/Julian-test`, used for every test, mock or simulator run on either side.
- All payloads are UTF-8 JSON with `"v":1`, and at most 2 KB.

| Topic | Direction | QoS / retained | Content |
|---|---|---|---|
| `cmd` | user → UNO Q | | natural language |
| `status` | UNO Q → all | retained | UNO Q status |
| `robot/skill` | UNO Q → Pi | QoS 1 | one signed skill command |
| `robot/ack` | Pi → UNO Q | QoS 1 | the skill's lifecycle |
| `robot/heartbeat` | Pi → all, 1 s | QoS 0, **retained** | robot state |
| `robot/brain_heartbeat` | UNO Q → Pi, 1 s | QoS 0 | **signed** |
| `robot/skills` | Pi → all | QoS 1, **retained** | manifest |
| `robot/estop` | anyone → Pi | any | any payload = stop now; never signed, never blocked |
| `robot/telemetry` | Pi → all, ~10 Hz | QoS 0 | IMU, only when an IMU is present |

## Signing (skill commands and brain heartbeats)
- `sig = HMAC-SHA256(key, json.dumps(msg_without_sig, sort_keys=True, separators=(",",":")))`,
  with the default `ensure_ascii=True`. `sig` is lowercase hex.
- The receiver re-serialises the parsed message the same way and compares with `hmac.compare_digest`.
- **Key:** the secret file's text, whitespace stripped, UTF-8, used as-is (not hex-decoded).
  At least 32 characters, file mode 600, never committed, never sent over MQTT.
- **Test vector:**
  - key `b"test-key-not-a-real-secret"`;
  - message `{"v":1,"id":"00000000-0000-4000-8000-000000000000","ts":1796400000,"skill":"walk","args":{"direction":"forward","steps":3,"speed":"slow"}}`;
  - canonical `{"args":{"direction":"forward","speed":"slow","steps":3},"id":"00000000-0000-4000-8000-000000000000","skill":"walk","ts":1796400000,"v":1}`;
  - sig `e2123ee7a91a502e3e54ba5f54bda1b93d5218bcb6bacae16cb19729ad2330f8`.
  - Both sides verified it on 2026-12-04.

## Skill command (`robot/skill`)
```
{"v":1,"id":"<uuid4>","ts":<int unix s>,"skill":"<name>","args":{...},"sig":"<hex>"}
```
- The Pi rejects a bad signature, a `ts` more than **10 s** off its clock, or an id it has already
  seen. It keeps seen ids for 600 s and records an id before checking its args.
- **A duplicate of an id that was already accepted is ignored silently.** QoS 1 can deliver
  a message twice.
- Only one skill runs at a time. The exceptions are `stop` and `resume`.

## Ack (`robot/ack`)
```
{"v":1,"id":"<same>","state":"accepted|rejected|started|done|error|stopped","reason":"<code>",
 "result":{...}, "max_duration_s":<n>, "pi_ms":<n>}
```

**Flow:** `accepted` → `started` → `done`, `error` or `stopped`; or a single `rejected`.

| `state` | When | `reason` |
|---|---|---|
| `rejected` | refused before acceptance | `bad_format`, `bad_sig`, `expired`, `replay`, `unknown_skill`, `bad_args`, `busy`, `estopped`, `fault`, `brain_offline`, `low_voltage`, `over_voltage`, `too_hot`, `wrong_pose`, `wrong_state`, `no_imu`, `still_unsafe` |
| `stopped` | ended by stop / estop / brain loss / disconnect | `stop`, `estop`, `brain_offline`, `disconnected` |
| `error` | the skill failed | `tilt`, `low_voltage`, `too_hot`, `unsafe`, `fault` |

**Other fields:**
- `started` carries `max_duration_s` **for this call**. The UNO Q times out at
  `min(manifest value, this value) + 5 s`.
- `done` carries `result`, an object; it may be empty.
- `pi_ms` is optional, on `accepted`.

## Heartbeat (`robot/heartbeat`, 1 s, retained)
```
{"v":1,"ts":<int>,"state":"idle|executing|stopped|fault|offline","latched":bool,"reason":"<code or empty>",
 "skill":str|null,"id":str|null,"pose":"stand|sit|zero|limp|unknown","battery_v":null, ...extras}
```
- **Extras the UNO Q ignores if it doesn't know them:** `brain_online`, `dry_run`,
  `servo_v_min`, `servo_v_max`, `servo_temp_max`, `pi_undervolt`, `imu`, `tilt`, `uptime_s`.
- `battery_v` is `null`: the Pi can't measure the battery. The servo supply is in `servo_v_min`/`servo_v_max`.
- **Last will and clean shutdown:** `{"v":1,"state":"offline"}`, retained.
- **Freshness:** receivers judge it by arrival time. A retained copy received on subscribe doesn't count as fresh.

## Stop semantics
| Cause | Robot does | State |
|---|---|---|
| `robot/estop`, IMU tilt | freeze and hold (never limp) | `stopped`, `latched:true`, reason `estop`/`tilt` |
| `stop` skill, brain heartbeat missing for 3 s while executing, broker disconnect | freeze and hold | `stopped`, `latched:false` |
| servo bus or internal error | (none) | `fault`; latched by definition |
| startup | never moves | `stopped`, `latched:false`, or `fault` |

- A **latched** stop or `fault` clears only with a signed `resume` (`args:{}`).
- `resume` is allowed only from `stopped` or `fault`; otherwise `rejected: wrong_state`.
  It is refused with `still_unsafe` above 12° of tilt, and it never moves the robot.
- An **unlatched** stop clears with the next valid motion skill.
- With no valid brain heartbeat in the last 3 s, motion skills are `rejected: brain_offline`.
  Non-motion skills still work.
- The UNO Q never retries a failed step, and it never puts `stop` or `resume` in an LLM plan.
  `resume` is only sent when a user sends the exact word `resume`.

## Brain heartbeat (`robot/brain_heartbeat`, UNO Q → Pi, 1 s)
```
{"v":1,"ts":<int>,"sig":"<hex>"}       signed as above; ts within 10 s
```
Unsigned or badly signed heartbeats are dropped.

## Manifest (`robot/skills`, retained)
```
{"v":1,"version":"<semver>","robot":{"name":"rocky","legs":5,"dry_run":bool,"imu":str|null},
 "skills":[{"name":"<a-z0-9_>","description":"<= 100 chars","args":{...},
            "max_duration_s":<n <= 60>,"motion":bool, ...extras}]}
```
- **Args:** `{"type":"enum","values":[...]}`, `{"type":"int","min","max"}` or
  `{"type":"number","min","max"}`, each with an optional `"default"`. If there is no default,
  the arg is required. `bool` is not used.
- **Limits:**
  - at most **12** skills and 4 args per skill;
  - at most 8 enum values, each matching `[a-z0-9_]{1,16}`;
  - skill names match `[a-z][a-z0-9_]{0,23}`;
  - `max_duration_s` at most 60 (D3: walks are made faster to fit).
- `"motion": false` marks query skills such as `get_state` and `read_imu`. The UNO Q leaves those
  out of the LLM's choices: it reports robot state and the IMU itself, from heartbeat and telemetry.
- `stop` and `resume` are reserved and never listed. Extra keys such as `starts_from` and `ends_in` are allowed.
- The Pi republishes whenever the retained copy differs from its own.
- **Open:** the meaning of `walk`'s direction is decided after the other skills work.

## Telemetry (`robot/telemetry`, ~10 Hz, only with an IMU)
```
{"v":1,"ts","yaw","pitch","roll","tilt","tilt_warning":bool,"yaw_is_relative":bool,"imu_model":str}
```
Angles are in degrees.
