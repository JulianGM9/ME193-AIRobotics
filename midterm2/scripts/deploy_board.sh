#!/bin/sh
# Copy the lock app to the UNO Q over adb, then (re)start it (Phase 6, DECISIONS.md D32).
#
# Run from midterm2/ with the board connected over USB:
#   sh scripts/deploy_board.sh            # copy and start
#   sh scripts/deploy_board.sh --no-start # copy only
# Over Wi-Fi instead (needed once the board's USB-C port is taken by the hub and webcam):
#   BOARD=arduino@10.247.137.94 sh scripts/deploy_board.sh
#
# The board app is assembled from the SAME files the Mac uses (preprocess.py, lockfsm.py, matrix.py, ...),
# so the two can't drift apart: board/fingerlock holds only what is board-specific.
set -e
cd "$(dirname "$0")/.."
APP=/home/arduino/ArduinoApps/fingerlock
STAGE=build/fingerlock

[ -f configs/lock.yaml ] || { echo "configs/lock.yaml missing: set your code first (see configs/lock.example.yaml)"; exit 1; }
[ -f models/model.onnx ] || { echo "models/model.onnx missing: run scripts/export_onnx.py first"; exit 1; }
if [ -n "$BOARD" ]; then
    run() { ssh "$BOARD" "$1"; }
    push() { scp -rq "$1" "$BOARD:$2"; }
    run true || { echo "Can't ssh to $BOARD"; exit 1; }
else
    run() { adb shell "$1"; }
    push() { adb push "$1" "$2" >/dev/null; }
    adb get-state >/dev/null 2>&1 || { echo "No board on adb (adb devices). Plug the UNO Q into this computer, or set BOARD=arduino@<ip>"; exit 1; }
fi

rm -rf "$STAGE"
mkdir -p "$STAGE/python/handlock" "$STAGE/python/models" "$STAGE/python/configs" "$STAGE/python/data/raw"
cp -R board/fingerlock/app.yaml board/fingerlock/sketch "$STAGE/"
cp board/fingerlock/python/main.py board/fingerlock/python/requirements.txt scripts/benchmark.py "$STAGE/python/"
cp handlock/__init__.py handlock/preprocess.py handlock/lockfsm.py handlock/matrix.py handlock/portable.py \
   handlock/camera.py handlock/hardware.py handlock/events.py "$STAGE/python/handlock/"
cp models/model.onnx models/model.npz models/preprocess.json models/parity_s06.npz "$STAGE/python/models/"
cp configs/lock.yaml configs/camera.json "$STAGE/python/configs/"
cp -R data/raw/S06 "$STAGE/python/data/raw/"  # the benchmark's test images

run "[ -d $APP ] || arduino-app-cli app new fingerlock"
run "rm -rf $APP/python/handlock $APP/python/models $APP/python/configs $APP/sketch"
for item in app.yaml sketch python; do
    push "$STAGE/$item" "$APP/"
done
echo "copied to $APP"

if [ "$1" != "--no-start" ]; then
    echo "starting (the first start compiles the sketch and installs onnxruntime: a few minutes)..."
    run "arduino-app-cli app restart $APP"
fi
cat <<EOF

(over USB use "adb shell", over Wi-Fi "ssh arduino@<ip>")
logs:       adb shell arduino-app-cli app logs $APP --follow
stop:       adb shell arduino-app-cli app stop $APP
attempts:   adb pull $APP/python/data/attempts.jsonl logs/board_attempts.jsonl
benchmark:  adb shell 'docker exec \$(docker ps -qf label=cc.arduino.app.path=$APP) /app/.cache/.venv/bin/python /app/python/benchmark.py'
EOF
