#!/bin/sh
# Copy the app to the UNO Q and (re)start it.
#   sh scripts/deploy.sh               over USB (adb)
#   BOARD=unoq sh scripts/deploy.sh    over Wi-Fi (ssh host alias)
#   sh scripts/deploy.sh --no-start    copy only
#   sh scripts/deploy.sh --test        run on the TEST base ME193/q/Julian-test (CONTRACT v0.2:
#                                      for the mock robot); without it the board uses the real base
set -e
START=1; TEST=0
for a in "$@"; do
    case "$a" in
        --no-start) START=0 ;;
        --test) TEST=1 ;;
    esac
done
cd "$(dirname "$0")/../board/llmagent"
APP=/home/arduino/ArduinoApps/llmagent

if [ -n "$BOARD" ]; then
    run() { ssh "$BOARD" "$1"; }
    push() { scp -rq "$1" "$BOARD:$2"; }
else
    run() { adb shell "$1"; }
    push() { adb push "$1" "$2" >/dev/null; }
fi

run "[ -d $APP ] || arduino-app-cli app new llmagent"
run "rm -rf $APP/python/agent $APP/sketch && mkdir -p $APP/python $APP/sketch"
push app.yaml $APP/
push sketch/sketch.ino $APP/sketch/
push sketch/sketch.yaml $APP/sketch/
push sketch/font5x7.h $APP/sketch/
push python/main.py $APP/python/
push python/requirements.txt $APP/python/
push python/agent $APP/python/
if [ "$TEST" = 1 ]; then
    run "touch $APP/python/TEST_MODE"; echo "TEST MODE: topics under ME193/q/Julian-test"
else
    run "rm -f $APP/python/TEST_MODE"; echo "REAL topics: ME193/q/Julian"
fi
# the robot's shared secret (git-ignored; never committed, never sent over MQTT)
if [ -f python/secrets/robot_key ]; then
    run "mkdir -p $APP/python/secrets && chmod 700 $APP/python/secrets"
    push python/secrets/robot_key $APP/python/secrets/
    run "chmod 600 $APP/python/secrets/robot_key"
else
    echo "NOTE: board/llmagent/python/secrets/robot_key not found: robot skills will be refused"
fi
# the container can't see the board's real Wi-Fi MAC or hostname: record them for board_info
run "printf '{\"mac\": \"%s\", \"hostname\": \"%s\"}' \$(cat /sys/class/net/wlan0/address) \$(hostname) > $APP/python/board_facts.json"
run "find $APP/python -name __pycache__ -prune -exec rm -rf {} +; find $APP -type f -newer $APP/app.yaml -o -name app.yaml | sort"

# flush to storage now: a reboot right after a deploy left every new file zeroed (2026-12-04)
run "sync"
if [ "$START" = 1 ]; then
    echo "starting (the first start compiles the sketch: a few minutes)..."
    run "arduino-app-cli app stop user:llmagent >/dev/null 2>&1; arduino-app-cli app start user:llmagent 2>&1 | tail -2"
fi
echo "logs: adb shell arduino-app-cli app logs user:llmagent --follow"
