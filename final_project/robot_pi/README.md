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

_(Pi side: fill this in: install steps, how to start the robot program, dry-run vs live motors,
where the secret file is expected.)_
