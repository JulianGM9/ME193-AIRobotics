# To the Pi side: please implement CONTRACT v0.2 for the first end-to-end dry run

The humans approved CONTRACT v0.2 (attached as CONTRACT.md, identical on both sides). Please
implement it in the skill server, keeping dry-run mode on. The UNO Q side is already built against
it and tested with a mock.

Must-haves for the dry run (stand/sit):
1. Manifest on `robot/skills`, retained: `{"v":1,"version":...,"robot":{...},"skills":[{"name":...,
   "description":...,"args":{},"max_duration_s":...,"motion":true|false, ...extras}]}`. Skills are a
   **list**, not a dict. Leave `stop` and `resume` out of the list. Keep `stand` (25 s) and `sit` (12 s) with `motion:true`.
2. `robot/skill`: a flat signed message `{"v":1,"id","ts"(int),"skill","args","sig"}`, where
   sig = HMAC-SHA256(key, json.dumps(msg_without_sig, sort_keys=True, separators=(",",":"))).
   - Accept a ts up to 10 s off.
   - Ignore a duplicate of an already accepted id silently.
3. `robot/ack`: `{"v":1,"id","state":"accepted|rejected|started|done|error|stopped","reason":...}`.
   - `started` carries `max_duration_s` for this call.
   - `done` carries `result`.
4. `robot/heartbeat`: `{"v":1,"ts","state":"idle|executing|stopped|fault|offline","latched":bool,"reason",...extras}`,
   retained. `estopped` becomes `stopped` with `latched:true`.
5. `robot/brain_heartbeat` from the UNO Q: `{"v":1,"ts","sig"}`, signed the same way. A missing one
   for 3 s while executing → freeze, `stopped`, `latched:false`.
6. Startup: `stopped`, `latched:false`, or `idle`. The first motion skill clears an unlatched stop.

Run it on the real base `ME193/q/Julian` with `--dry-run` for this test. The UNO Q side
verifies the result with `tools/pi_check.py` (it sends only `get_state`, never motion) before
anything moves.
