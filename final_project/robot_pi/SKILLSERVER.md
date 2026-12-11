# Rocky skill server

Receives signed skill commands over MQTT (see `CONTRACT.md` and
`docs/contract_v0.2_proposal.md`), validates them and runs them safely.

## Run by hand

```bash
cd ~/3DPrintRobotics
.venv/bin/python -m skillserver --dry-run                    # simulated servos (safe)
.venv/bin/python -m skillserver --dry-run --selftest-skills  # + latency test skill
.venv/bin/python -m skillserver                              # REAL servos
```
Ctrl+C stops it. The servos keep holding where they are (never limp).

The server owns the serial port. Stop it before using `tools.pose`, `tools.walk`
or `tools.calibrate`.

## As a service

```bash
sudo cp deploy/rocky-skills.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now rocky-skills   # start now and at boot
sudo systemctl stop rocky-skills           # stop
sudo systemctl start rocky-skills          # start
journalctl -u rocky-skills -f              # live log
```
The unit runs in DRY-RUN until `ROCKY_DRY_RUN=1` is changed to `0` in the unit file.

## Tests and measurements

```bash
.venv/bin/python -m unittest tests.test_contract       # offline
.venv/bin/python -m tools.skill_test_pub suite         # against a running server
.venv/bin/python -m tools.skill_test_pub rtt -n 100
.venv/bin/python -m tools.skill_test_pub estop -n 20   # server needs --selftest-skills
```
- `logs/skillserver.jsonl`: every command, ack, freeze, health problem (JSON lines).
- `logs/measurements.jsonl`: results from the measurement runs.

## Key

`~/.config/rocky/skill_hmac.key` (mode 600). The UNO Q needs the same file. Copy it
over a private channel (scp/USB), never over MQTT or chat. Create it with
`python -m skillserver --create-key` (it refuses to overwrite an existing key).

## Settings

`config/skillserver.yaml`: broker, thresholds (voltage, temperature, tilt), heartbeat
timeouts, IMU address. Robot geometry and joint limits stay in `config/robot.yaml` and
`config/servos.yaml`.
