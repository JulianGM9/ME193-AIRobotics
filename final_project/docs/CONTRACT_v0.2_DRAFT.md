# CONTRACT v0.2: DRAFT for the humans to decide

Source: CONTRACT.md v0.1, plus the Pi side's as-built report (2026-12-04).

**Status:** not in force. `CONTRACT.md` stays v0.1 until you approve this. Then it becomes
`CONTRACT.md` v0.2, both sides implement it, and the Pi team gets an identical copy.

**Where the two sides agree:**
- The test vector matches on both sides.
- Both are Python.
- Both use the same key handling (UTF-8 text, not hex).
- The Pi side recommends moving to v0.1 almost everywhere.

So most of v0.2 is v0.1 with the gaps filled in. Items marked **[DECIDE]** need you.
Each one shows my recommendation and the Pi side's position.

---

## Unchanged from v0.1
- Broker test.mosquitto.org (ws 8080 / tcp 1883); base `ME193/q/<NAME>`, NAME = Julian.
- Topics: `cmd`, `status`, `robot/skill`, `robot/ack`, `robot/heartbeat`,
  `robot/brain_heartbeat`, `robot/skills`, `robot/estop`, `robot/telemetry`.
- Every payload is UTF-8 JSON with `"v":1`. The UNO Q never retries.
- **Signing:** `sig = HMAC-SHA256(key, json.dumps(msg_without_sig, sort_keys=True, separators=(",",":")))`,
  with the default `ensure_ascii=True`.
  - The key is the secret file's text, whitespace stripped, UTF-8, not hex-decoded,
    at least 32 characters, file mode 600.
  - The test vector gives `e2123ee7…30f8`; both sides verified it.
- **Skill command:** flat `{"v":1,"id","ts","skill","args","sig"}`.
  - `id` is a uuid4 (the Pi accepts any 1–64 character string).
  - `ts` is an integer.
  - The Pi rejects a bad signature, a `ts` more than 10 s off its clock, or an id it has already seen.
  - The Pi keeps seen ids for 600 s and records an id before checking its args.

## New or clarified in v0.2

**1. Test topics.**
- Any test or mock run, by either side, uses base `ME193/q/Julian-test`. Both sides agreed.
- The real base is used only by the real Pi and the real UNO Q.

**2. Acks** (the Pi moves from `status`/`code`/`detail` to these):
```
{"v":1,"id","state":"accepted|rejected|started|done|error|stopped","reason":"<code>",
 "result":{...} (done), "max_duration_s": n (started, see 7), "pi_ms": n (accepted, optional)}
```
- `rejected`: refused before acceptance. `reason` is one of `bad_format`, `bad_sig`,
  `expired`, `replay`, `unknown_skill`, `bad_args`, `busy`, `estopped`, `fault`,
  `brain_offline`, `low_voltage`, `over_voltage`, `too_hot`, `wrong_pose`, `wrong_state`,
  `no_imu`, `still_unsafe`.
- `stopped`: the skill was ended by `stop`, `estop`, `brain_offline` or `disconnected`.
- `error`: the skill failed, with reason `tilt`, `low_voltage`, `too_hot`, `unsafe` or `fault`.
- A duplicate id that was already accepted is **ignored silently**: no `rejected: replay` ack,
  so a QoS 1 re-delivery doesn't look like a failure.

**3. Heartbeat:**
```
{"v":1,"ts":<int>,"state":"idle|executing|stopped|fault|offline","latched":bool,"reason":str,
 "skill":str|null,"id":str|null,"pose":"stand|sit|zero|limp|unknown",
 "battery_v":float|null, ...extras}
```
- The extras are the Pi's own fields: `brain_online`, `dry_run`, `servo_v_min`/`servo_v_max`,
  `servo_temp_max`, `pi_undervolt`, `imu`, `tilt` and `uptime_s`. The UNO Q ignores fields it
  doesn't know.
- **Retained** (the Pi's choice, accepted). The last will is `{"v":1,"state":"offline"}`.
  The UNO Q judges freshness by the arrival time, not by the retained copy.
- The Pi's `estopped` becomes `state:"stopped", latched:true, reason:"estop"`.
- `fault` is always latched.

**4. Startup:** the Pi starts `stopped`, `latched:false`, or `fault`. It never moves at startup.
v0.1's "restart → stopped" is kept, and it doesn't latch, so no `resume` is needed after a reboot.

**5. Stops:**
- `robot/estop` and IMU tilt → freeze and hold, latched. Only a signed `resume` clears them.
- A brain timeout (3 s), a broker disconnect or a `stop` skill → freeze and hold, **not
  latched**. The next valid motion skill continues.
- **v0.1's "go to a safe pose" becomes "freeze and hold".** This was decided on the Pi side
  by the humans.
- `resume`: a signed skill with `args:{}`. It is allowed only from stopped or fault; otherwise
  `rejected: wrong_state`. It is refused with `still_unsafe` above 12° of tilt, and it never moves the robot.

**6. Manifest** (the Pi moves to the v0.1 list format):
```
{"v":1,"version":"<semver>","robot":{"name":"rocky","legs":5,"dry_run":bool,"imu":str|null},
 "skills":[{"name","description","args":{...},"max_duration_s":n, ...extras}]}
```
- Arg types: `enum` (`values`), `int` (`min`/`max`), `number` (`min`/`max`), each with an
  optional `default`. `bool` is **not** used: make it an `enum` of `on`/`off` if one is ever needed.
- The UNO Q ignores extra keys such as `starts_from`, `ends_in` and `motion`. Its parser only
  reads the keys it knows. (This answers the Pi side's question.)
- `stop` and `resume` are **not listed**: they are reserved, and the LLM never plans them.
  The UNO Q's parser already drops them.
- The Pi republishes its manifest if the retained copy differs (already built on the Pi).

**7. Duration per call.** A skill's manifest `max_duration_s` is its upper bound. The
`started` ack carries the bound **for this call**, for example a 2-step walk. The UNO Q times out at
`min(manifest, started value) + 5 s`.

**8. Brain heartbeat:** **[DECIDE]** see D1.

**9. Telemetry** (about 10 Hz, not retained, only when an IMU is present):
```
{"v":1,"ts","yaw","pitch","roll","tilt","tilt_warning":bool,"yaw_is_relative":bool,"imu_model":str}
```
- The Pi renames `imu` to `imu_model`.
- The new LSM6DSOX + LIS3MDL makes yaw absolute, so `yaw_is_relative` is false. Its driver is still to be written.

**10. Maximum payload 2 KB.** The manifest must fit too. The Pi checks this once its motion skills exist.

---

## Decisions for you

| # | Question | My recommendation | The Pi side's position |
|---|---|---|---|
| D1 | Brain heartbeat signed or unsigned? | **Signed**: `{"v":1,"ts":<int>,"sig"}`, the same canonical scheme. On a public broker anyone could otherwise fake the heartbeat and keep a skill running after the UNO Q dies, which defeats the main safety net. It costs about 1 ms. | Already requires signing; either is OK if decided |
| D2 | `walk` direction: `direction_deg` 0–359, or an enum? | **Enum** `forward|backward|left|right` with **forward = towards leg 1**. A 0.8B model handles words much more reliably than angles, and the grammar can constrain an enum completely. Angles can come later as a separate skill, for example `turn`. | Planned `direction_deg`; asks for an agreed meaning |
| D3 | Long skills: `walk` normal takes 25 + 15×steps s, up to 175 s, which breaks the UNO Q's 60 s per skill and 90 s per plan | **Allow up to 180 s per skill and 180 s per plan**, with item 7 so short walks still time out quickly. The brain heartbeat and `stop` keep long skills safe. The alternative is capping steps at 2. | Raises the conflict; no preference |
| D4 | At most 8 skills, but 11 are planned | **Raise to 12**, with `stop`/`resume` left out of the manifest. Every skill costs prompt tokens (about 40 each) and adds a chance of confusion, so `pose` could merge into `stand`/`sit`. | Suggests leaving out stop/resume and merging pose |
| D5 | `battery_v` | `null`, plus the existing `servo_v_min` extra. Don't relabel the servo voltage as battery. | Proposes servo_v_min or null |
| D6 | Timestamp window: v0.1 says 10 s, the Pi uses 5 s | **10 s** (v0.1). The UNO Q refuses to send if the clocks differ by more than 5 s, so both checks are covered. | Will move to v0.1 |

---

## What changes on the UNO Q once this is approved

- The ack parser reads `latched`, `reason` and `max_duration_s` from `started` (item 7).
- Preflight accepts `stopped` with `latched:false` (item 5), and still refuses `fault` and latched stops.
- The heartbeat parser reads the retained `offline` state.
- The brain heartbeat is signed (if D1 is signed).
- New limits from D3 and D4.
- The mock robot moves to `ME193/q/Julian-test` and mirrors v0.2, including the Pi's real skills:
  `get_state` and `read_imu`, then the motion skills when they exist.
- The prompt examples are rewritten for the Pi's real skills, for example `stand`, `sit`,
  `wave leg 1-5` and `walk`.
