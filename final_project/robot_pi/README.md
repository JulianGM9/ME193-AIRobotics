# robot_pi/ — Raspberry Pi code for "rocky"

**If you are Claude Code running on the Pi: this folder is where your code goes.**

This repository holds the whole ME193 final project. The UNO Q side (LLM planner, validator,
MQTT, laptop GUI) lives in the rest of `final_project/`. The robot side (the Raspberry Pi
program that receives signed skills over MQTT and moves rocky's five legs) lives **here and
only here**.

## Where things are

| Path | What |
|---|---|
| `final_project/robot_pi/` | **Pi code: write only inside this folder** |
| `final_project/CONTRACT.md` | The MQTT contract both sides follow (v0.2). Read it; don't change it |
| `final_project/docs/PI_*.md` | Prompts the UNO Q side sent to the Pi (handoff, v0.2, wave) |
| everything else | UNO Q / laptop code: do not edit |

## Suggested layout (adapt to what already exists on the Pi)

```
robot_pi/
  README.md          this file (add a "How to run" section below)
  requirements.txt   pip dependencies
  rocky/             the robot program: MQTT client, signature check, skills, servo control
  tests/             tests, if any
  config.example.*   example config with the secret path, never the secret itself
```

## Rules

1. **Never commit the shared secret** (the HMAC key used to sign skills and heartbeats), or any
   other credential, token or password. Keep it outside the repo, or in `robot_pi/secrets/`,
   which `.gitignore` here excludes. Before every commit, run `git status` and
   `git diff --cached` and check that no key is in them. If one ever gets committed, stop
   and tell the user: the key must be replaced, not just deleted from the repository.
2. Only add files under `final_project/robot_pi/`. Do not edit files outside it. If something
   outside needs to change (e.g. the contract), write it up and ask the user.
3. Branch: `final-project`. Run `git pull --rebase` before you push; the UNO Q side pushes to the
   same branch, but to different folders, so conflicts should not happen.
4. Commit only when the user asks. Use clear messages, prefixed `robot_pi:`.

## First-time setup on the Pi

```bash
git clone --branch final-project https://github.com/JulianGM9/ME193-AIRobotics.git
cd ME193-AIRobotics/final_project/robot_pi
# copy the robot program in here (not the secret), then:
git add .
git status            # check: no key, no venv, no logs
git commit -m "robot_pi: rocky robot program"
git pull --rebase && git push
```

Pushing needs GitHub credentials on the Pi (e.g. `gh auth login`, or a fine-grained personal
access token limited to this one repository). The user sets that up; never paste a token in chat.
If the robot code already lives in another folder on the Pi, either move it here or copy it in
before each commit. Ask the user which they prefer.

## How to run

Rocky is a 5-legged robot: 10 LX-16A bus servos on a BusLinker (USB serial), plus a hobby
servo claw on GPIO18. The skill server takes signed skills from the UNO Q over MQTT
(`../CONTRACT.md`, v0.2) and runs them on the servos.

### What's here

| Folder | Contents |
|---|---|
| `pentapod/` | servo bus driver, config, motion limits, gaits (`gait.py`, `trot.py`), live driving (`drive.py`), poses and moves |
| `skillserver/` | the MQTT skill server: contract signing, safety gate, skills, claw, IMU |
| `webapp/` | driving app: a web page with a joystick, for a phone or computer (`python -m webapp`) |
| `tools/` | hands-on scripts: scan, ID assignment, calibration, `pose`, `walk`, `trot`, `drive` (keyboard), `console`, `hobby_servo` |
| `config/` | `robot.yaml` (geometry, poses, gait, claw), `servos.yaml` (calibrated limits), `skillserver*.yaml` |
| `pi_archive/` | logs, plots and old config saved from the original Pi, and `PI_SETUP.md`: how to set up a new one |
| `tests/` | offline tests (no servos, no broker needed) |
| `deploy/` | systemd unit for running at boot |
| `SKILLSERVER.md` | skill server details: topics, skills, safety |

### Install (once)

```bash
cd final_project/robot_pi
python3 -m venv --system-site-packages .venv   # system site packages for lgpio
.venv/bin/pip install -r requirements.txt
```

Claw (hardware PWM on GPIO18, physical pin 12): add `dtoverlay=pwm,pin=18,func=2` to
`/boot/firmware/config.txt` and reboot.

### The secret key

The skill server reads the shared HMAC key from `~/.config/rocky/skill_hmac.key`. It lives
outside the repo, with mode 600 (`chmod 600 ~/.config/rocky/skill_hmac.key`). The path is set by
`key_file` in `config/skillserver.yaml`. Get the key from the UNO Q side by hand. Never commit it,
send it over MQTT, or paste it in chat.

### Run

Always power the servos (7.4 V supply) before plugging in the BusLinker USB.

```bash
# Tests (offline, nothing moves)
.venv/bin/python -m unittest discover -s tests

# Skill server, dry run: MQTT and the contract are real, servos are simulated
.venv/bin/python -m skillserver --dry-run --config config/skillserver-test.yaml

# Skill server, live motors, TEST topic base (ME193/q/Julian-test/)
.venv/bin/python -m skillserver --config config/skillserver-test.yaml

# Skill server, live motors, REAL topic base (ME193/q/Julian/), only with the real UNO Q
.venv/bin/python -m skillserver
```

Stop the server with Ctrl+C. The first Ctrl+C runs the shutdown protocol: it opens the claw
and moves the legs straight to stand. A second Ctrl+C aborts that motion.

Manual tools (no MQTT):

```bash
.venv/bin/python -m tools.console [--dry-run]   # type skills by hand: stand; walk 1 4; claw close
.venv/bin/python -m tools.pose                  # keyboard poses, wave, claw open/grip
.venv/bin/python -m tools.drive [--dry-run]     # drive with the keyboard: hold WASD / arrows to walk, J / L to turn, I / K = height, O / C = claw
.venv/bin/python -m tools.trot --toward 1 --steps 0 --smooth --speed 45   # walk until Ctrl+C
.venv/bin/python -m tools.trot --toward 1 --steps 4 --dry-run --plot     # plan and plot only
.venv/bin/python -m tools.hobby_servo --hw     # move the claw servo by hand
```

Driving app (phone or computer on the same Wi-Fi):

```bash
.venv/bin/python -m webapp --dry-run            # try it, nothing moves
.venv/bin/python -m webapp                      # real robot
```

Open the address it prints. There is no password: anyone on that Wi-Fi who opens the
address can drive the robot.

Only run one program that uses the servo bus at a time. `tools.console` refuses to start while
the skill server is running.

### Dry run vs live

- `--dry-run` uses a simulated servo bus and simulated claw: every skill is planned and
  limit-checked, but nothing moves. Use it for every new skill and every MQTT test.
- Live mode moves the robot. Every target is clamped to the calibrated limits in
  `config/servos.yaml`, and joint speed is capped by `motion.max_speed_dps` in `robot.yaml`. If
  the bus voltage is low, motion skills are rejected.

### Start at boot (optional)

`deploy/rocky-skills.service` is a systemd unit. Edit its `WorkingDirectory` and `ExecStart`
paths to match this folder, then:

```bash
sudo cp deploy/rocky-skills.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now rocky-skills      # stop: sudo systemctl stop rocky-skills
journalctl -u rocky-skills -f                 # logs
```
