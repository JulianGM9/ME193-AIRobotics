# pi_archive: files from rocky's Raspberry Pi that git didn't track

Saved on 2026-12-18 before the Pi ("3drocky", a Raspberry Pi 4) was decommissioned.
None of this is needed to run the robot. It is kept as a record.

| Path | What it is |
|---|---|
| `logs/skillserver.jsonl` | The skill server's event log, 2026-12-04 to 12-11 (MQTT commands, acks, faults) |
| `logs/measurements.jsonl` | Test-suite results and MQTT latency measurements (round trip, e-stop to ack) |
| `plots/gait_plan.html`, `plots/trot_plan.html` | Joint-angle plots of the wave gait and trot plans (open in a browser) |
| `config_2026-12-04/` | `robot.yaml` and `servos.yaml` as they were on 2026-12-04, before the code moved into this repo. Leg 3's lift servo was disabled then |
| `hello.py` | The first script run on the Pi: checks Python and gpiozero |
| `PI_SETUP.md` | How the Pi was set up, to rebuild it on a new board |

Not saved here: the shared HMAC key (secret; see `PI_SETUP.md`), Wi-Fi and SSH
credentials, the Python virtual environment (rebuild it from `requirements.txt`),
and logs written by the offline tests.
