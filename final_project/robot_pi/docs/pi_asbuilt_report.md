# Pi side as-built protocol report (reply to the UNO Q sync request, 2026-12-04)

**Root cause of the mismatch:** the Pi side was only ever given the v0.1 *topic diagram*,
not the written v0.1 text you quoted. Every field-level detail below was designed on the
Pi side without it. No code has been changed because of your message. File references
are `path:line` in `~/3DPrintRobotics`.

## 1. As-built protocol, per topic

**`robot/skill`** (UNO Q → Pi). Parsed in `skillserver/contract.py:136` (`verify_skill`),
envelope check at `contract.py:108`, dispatched from `skillserver/server.py:224`.
```
{"body": "<JSON text>", "sig": "<64 hex>"}
body = {"id": str 1-64 chars, "ts": number (int or float, unix s), "skill": str, "args": object (optional, default {})}
```
Any other field inside `body` is rejected (`contract.py:26`). Payloads of 4096 bytes or
more are rejected. Retained messages on this topic are ignored.

**`robot/ack`** (Pi → UNO Q). Built in `server.py:115`. QoS 1, not retained.
```
{"id": str|null, "skill": str|null, "status": "accepted|started|done|error", "ts": float,
 "pi_ms": float          (accepted only: Pi receive -> accepted time),
 "code": str, "detail": str   (error only),
 "result": object        (done only),
 "duration_s", "max_duration_s"  (final ack of motion skills)}
```
`id`/`skill` are null when the message couldn't be parsed far enough to read them.

**`robot/heartbeat`** (Pi →). Built in `server.py:124`, published in `server.py:137`.
1 s, QoS 0, **retained**. Last will (`server.py:409`) and clean shutdown both publish
`{"state":"offline"}` (retained).
```
{"ts": float, "state": str, "reason": str, "pose": "stand|sit|zero|limp|unknown",
 "skill_id": str|null, "skill": str|null, "brain_online": bool,
 "servo_v_min": float V, "servo_v_max": float V, "servo_temp_max": int C,
 "pi_undervolt": bool, "imu": bool, "tilt": float deg|null, "dry_run": bool, "uptime_s": int}
```

**`robot/skills`** (Pi →, manifest). Built in `skillserver/skills.py:115`, published in
`server.py:140`. QoS 1, **retained**. The Pi also subscribes to this topic and
republishes whenever the retained copy differs from its own. That was added after your
mock's manifest replaced it.
```
{"version": "0.2", "robot": {"name": "rocky", "legs": 5, "dry_run": bool, "imu": str|null},
 "skills": {"<name>": {"description": str,
     "args": {"<arg>": {"type": "int|number|enum|bool", "min"?, "max"?, "values"?, "default"?}},
     "starts_from": [str], "ends_in": str, "max_duration_s": number, "motion": bool}}}
```

**`robot/brain_heartbeat`** (UNO Q → Pi). Handled in `server.py:211` and checked in
`contract.py:159`. Same signed envelope as a skill. `body` must be an object with a
numeric `ts` within ±5 s; other fields are ignored.

**`robot/estop`** (anyone → Pi). Handled in `server.py:190`. Any payload; the first 200
bytes are logged.

**`robot/telemetry`** (Pi →). `server.py:167`, payload from `skillserver/imu.py:131`. Only
sent when an IMU is detected. Details in section 9.

The Pi never publishes or subscribes to `cmd` or `status`.

## 2. Signing

- **Bytes covered:** `HMAC-SHA256(key, body.encode("utf-8"))`, over the exact `body` string
  as received (`contract.py:70`). Compared with `hmac.compare_digest` against `sig.lower()`.
- **Serialisation:** the Pi verifies the received bytes, so it doesn't depend on
  serialisation. Its own sender (`contract.py:74`, used by the test tool) uses
  `json.dumps(fields, separators=(",",":"))`, insertion order `id, ts, skill, args`, and the
  default `ensure_ascii=True`.
- **Key:** `contract.py:50`. The file's text, whitespace stripped, UTF-8 encoded, used raw
  (**not** hex-decoded), same as yours. The Pi requires at least 32 characters and file mode 600.
- **Signed:** `robot/skill`, `robot/brain_heartbeat`. **Not signed:** ack, heartbeat,
  manifest, telemetry, estop.
- **Test vector:** with your throwaway key, your v0.1 canonical string gives
  `e2123ee7a91a502e3e54ba5f54bda1b93d5218bcb6bacae16cb19729ad2330f8`, a **MATCH**.
  The same skill in the Pi's format:
  ```
  body (exact bytes signed) = {"id":"00000000-0000-4000-8000-000000000000","ts":1796400000,"skill":"walk","args":{"direction":"forward","steps":3,"speed":"slow"}}
  sig = d05a7fdbe63acc0253c16ff1e29a50d2bba6f06f0b43ded6bdcf6b15d30aa29f
  ```

## 3. Replay and time rules (`contract.py:129`, `contract.py:151`)

- `ts` must be a finite number (int or float) with `|pi_now - ts| <= 5 s`. The Pi is NTP-synced.
- `id`: any string of 1–64 characters (uuid4 is fine). Seen ids are kept in memory
  (id → time received) for 600 s and pruned on each command. They're lost on restart,
  which is safe because the 5 s window is much shorter.
- The id is recorded once the signature and `ts` are valid, *before* arg validation. So
  an id rejected for bad args can't be reused.

## 4. Ack lifecycle

- **Statuses:** `accepted`, `started`, `done`, `error`. There is no `rejected`: a refusal
  before acceptance is a single `error`.
- **A normal skill:** `accepted` → `started` → `done` (with `result`) or `error`. Instant
  skills (`get_state`, `read_imu`, `stop`, `resume`) go through all three in about 1 ms.
- **Busy:** a single `error`, code `busy`.
- **`stop` skill:** the stop itself gets `accepted`/`started`/`done` (`result: {"state"}`).
  The running skill ends with `error`, code `stop`.
- **E-stop (topic):** nothing is acked for the estop message itself. A running skill ends
  with `error`, code `estop`.
- **`done` with `result`:**

  | Skill | `result` contents |
  |---|---|
  | `get_state` | heartbeat fields + `joints`, `health_age_s`, `imu_reading` |
  | `read_imu` | telemetry fields |
  | `resume` | `{"state","pose"}` |
  | `stop` | `{"state"}` |
  | motion skills | their result, plus `duration_s`/`max_duration_s` |

**Codes:**

| When | Codes |
|---|---|
| Message refused before acceptance | `bad_format`, `bad_sig`, `expired`, `replay`, `unknown_skill`, `bad_args`, `busy`, `estopped`, `fault`, `brain_offline`, `low_voltage`, `over_voltage`, `too_hot`, `wrong_pose`, `wrong_state`, `no_imu`, `still_unsafe` |
| Skill ended early | `stop`, `estop`, `brain_offline`, `disconnected`, `tilt`, `low_voltage`, `too_hot`, `unsafe`, `fault` |

## 5. Heartbeat semantics

| `state` | Meaning |
|---|---|
| `idle` | ready |
| `executing` | running a motion skill |
| `stopped` | frozen and holding, **not latched**. Caused by a `stop` skill, brain timeout, broker disconnect, or a power/safety abort mid-skill. The next motion skill clears it. |
| `estopped` | frozen and **latched** (estop topic or IMU tilt) until a signed `resume` |
| `fault` | servo bus or internal error, or servos not answering at startup. Needs `resume`. |
| `offline` | last will or clean shutdown |

- `reason`: why the robot is stopped, e-stopped or in fault.
- `brain_online`: a valid signed brain heartbeat arrived less than 3 s ago.
- `dry_run`: the servos are simulated and nothing physical moves.
- **Rate:** 1 s.
- **Retained** so a new subscriber immediately sees the latest state, including `offline`
  from the last will. Use `ts` to judge freshness.

## 6. Brain heartbeat

- **Format:** signed envelope. `body` must contain a numeric `ts` within ±5 s; anything
  else is ignored.
- **Signature:** required (config `require_signed_brain_heartbeat: true`). Unsigned
  heartbeats are logged and dropped.
- **`src`:** just a label added by the Pi's own test tool; it means nothing.
- **Timeout:** 3 s.
  - While executing: freeze and hold → state `stopped`, reason `brain_offline`, and the
    running skill gets `error`/`brain_offline`. **It does not move to a safe pose:** the
    humans decided that automatic stops freeze in place.
  - While not executing: motion skills are refused with `brain_offline`. `get_state`,
    `read_imu`, `stop` and `resume` still work.

## 7. Manifest

Yes, the Pi publishes one, retained on `robot/skills` (format in section 1). You didn't
see it at about 17:50 UTC because your mock overwrote it and then cleared the retained
topic. At that time the Pi only republished on reconnect; now it republishes on any
overwrite. **The Pi server only runs during test sessions right now**, so there is
usually no live heartbeat.

**Skills implemented now** (all with no args):

| Skill | max_duration_s |
|---|---|
| `get_state` | 1 |
| `read_imu` | 1 |
| `stop` | 0.2 |
| `resume` | 1 |

There's also a hidden, dry-run-only `selftest_sweep` (`cycles` int 1–20, default 3, 40 s).
It exists only when the server is started with `--selftest-skills`.

**Motion skills aren't built yet.** The humans decided to wait until the hardware is
ready. Planned v1 skills:

| Skill | Args | max_duration_s |
|---|---|---|
| `stand` | none | 25 |
| `sit` | none | 8 |
| `pose` | `name` enum stand/sit/zero | 8 |
| `lift_leg` | `leg` 1–5, `height_deg` 5–30, `hold_s` 0–5 | 10 |
| `wave` | `leg` 1–5, `times` 1–5 | 15 |
| `walk` | `direction_deg` 0–359, `steps` 1–10, `stride_mm` 20–80, `speed` enum slow/normal | 25 + 15×steps (normal) |
| `relax` | none (only from sit) | 2 |

## 8. Estop and resume

- **`robot/estop`:** any payload, any QoS, retained or not. Pi-side handling: freeze and
  hold (never limp) in about 3 ms median, then state `estopped` (latched).
- **`resume`:** a signed skill with no args.
  - Allowed only from `stopped`, `estopped` or `fault`; otherwise `wrong_state`.
  - Refused with `still_unsafe` if IMU tilt is over 12°.
  - It never moves the robot.
- **Leaving plain `stopped`** (not latched) doesn't need a resume. The next valid motion
  skill continues.

## 9. Telemetry and IMU

- **Topic:** `robot/telemetry`, about 10 Hz, QoS 0, not retained, only when an IMU is detected.
- **Format:** `{"ts", "yaw", "pitch", "roll", "tilt", "tilt_warning", "yaw_is_relative", "imu": "mpu6050"}`.
  Angles are in degrees; pitch and roll are relative to the level reading taken at startup.
- **Hardware change:** the IMU was changed today to an **LSM6DSOX + LIS3MDL**. It's wired
  and verified on I²C, but the server driver for it isn't written yet. So no telemetry is
  published now, and `read_imu` returns `no_imu`.
- With the magnetometer, `yaw` will become an absolute heading.
- **Note:** `"imu"` is a string here, which would clash with your "nested under `imu`"
  parsing. The Pi will rename it.

## 10. Startup state and dry-run

- **Startup:** the Pi never moves at startup. It reads the servos and classifies the pose.
  The state is `idle`, or `fault` if servos don't answer. (v0.1 says a restart goes to
  `stopped`; the Pi doesn't do that yet.)
- **Dry-run:** set at launch only, with `--dry-run` or `ROCKY_DRY_RUN=1`. It can't be
  switched at runtime. It's reported in the heartbeat and in `manifest.robot.dry_run`.

## 11. Differences from v0.1

The Pi side recommends **moving to v0.1 almost everywhere**, since the UNO Q is already
built against it. The humans decide.

| Item | Recommendation | Why |
|---|---|---|
| `body`/`sig` envelope vs flat canonical | **Move to v0.1** | Both ends are Python, so canonical JSON is reliable, and the test vector matches |
| `"v":1` | **Move** | Free to add |
| `ts` int, ±10 s | **Move** | The Pi will accept int or float |
| 2 KB maximum payload | **Move** | The Pi's manifest has to fit too: check once motion skills exist |
| Ack `status` → `state`; `code` → `reason`; adds `rejected` and `stopped` | **Move** | `rejected` for refusals before acceptance, `stopped` for a skill ended by stop/estop/brain loss, `error` for failures. The Pi's codes become the `reason` values. |
| Heartbeat fields | **Move**, and keep the Pi's extras as additional fields | Extras like `brain_online` and `dry_run` are useful for debugging |
| `battery_v` | **Needs agreement** | The Pi can't measure the battery; the servo supply is regulated. Propose `battery_v` = lowest servo supply voltage, documented as such, or `null`. |
| `estopped` state | **Move** to `stopped` + reason `estop` | v0.1 has no `estopped` |
| Brain heartbeat signed vs unsigned | **Humans decide** | Public broker: an unsigned heartbeat can be spoofed to keep a skill running after the brain dies. The effect is limited by `max_duration_s`. If signed, use the same canonical scheme: `{"v":1,"ts",...,"sig"}`. |
| Manifest list format with `name`, `v`, semver | **Move** | Question: will your parser reject extra keys such as `starts_from` and `ends_in`? |
| Restart → `stopped` | **Move** | Safer |
| Brain loss → "stop, safe pose" | **Keep the Pi's freeze-and-hold** | Human decision. Change the v0.2 wording to "freeze". |
| Retained heartbeat | **Keep** | Last-will `offline` reaches you immediately, and you check `ts` age anyway |

**Conflicts the humans must decide:**
- `max_duration_s` must be at most 60, but `walk` with up to 10 steps needs about 175 s.
  Either cap `steps` at 2, or raise the limit.
- At most 8 skills, but 11 are planned for v1. Maybe leave `stop` and `resume` out of the
  manifest, since your LLM never produces them, and merge `pose` into `stand`/`sit`.
- Your v0.1 example uses `walk` `"direction":"forward"` (enum). The Pi plans
  `direction_deg` (int 0–359). The robot is symmetrical, so we need an agreed meaning for
  forward/back/left/right, for example relative to leg 1.

## 12. Pi test tools

- `tools/skill_test_pub.py` is a **scripted brain simulator for the Pi's own tests**. It
  sends signed brain heartbeats (`src: "test"`), test skills including `selftest_sweep`,
  deliberately malformed messages, and about 20 estops.
- It runs **only when launched by hand and isn't continuous**. It ran today from about
  17:49 to 17:54 UTC on the real shared topics.
- From now on the Pi's tests can use a separate base topic too (`topic_prefix` in
  `config/skillserver.yaml`). Propose `ME193/q/Julian-test/`.
