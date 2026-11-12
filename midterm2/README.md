# Finger-Code Lock

A lock box that opens when you show a code with your fingers under a webcam. A small convolutional neural network, written from scratch in PyTorch, counts the fingers (0–5, or an empty view). It runs on an **Arduino UNO Q**: the board's Linux side reads the webcam and runs the network, and its microcontroller drives an LED matrix, a button and the servo that opens the box. As an extension, each confirmed digit plays a note or chord in GarageBand over Wi-Fi, so the 8-digit code is the opening of C418's "Minecraft".

**How an attempt works:** press the button, then show each digit with 1–5 fingers, taking your hand out of view between digits. A digit counts only when the network gives the same answer for **8 frames in a row, each at least 85% confident**. The LED matrix shows the digits entered so far, a hold bar and a progress pip for each digit. A held fist deletes the last digit; the button cancels the attempt. The lock reads the whole code before answering, and never says which digit was wrong. Three wrong codes in a row cause a 30 s lockout, which doubles each time.

![One "3" passing through the network](reports/figures/feature_maps_3.png)

## The network

FingerCNN has **109,575 parameters**: 3 conv layers, each followed by ReLU and 2×2 max pooling, then one linear layer ([`handlock/model.py`](handlock/model.py)). Its input is the webcam's cropped view, in grayscale, resized to 96×128 and normalized per image.

| Layer | Output (C × H × W) | Parameters |
|---|---|---|
| input | 1 × 96 × 128 | 0 |
| conv1 5×5, 16 filters + ReLU | 16 × 96 × 128 | 416 |
| max pool 2×2 | 16 × 48 × 64 | 0 |
| conv2 3×3, 32 filters + ReLU | 32 × 48 × 64 | 4,640 |
| max pool 2×2 | 32 × 24 × 32 | 0 |
| conv3 3×3, 64 filters + ReLU | 64 × 24 × 32 | 18,496 |
| max pool 2×2 | 64 × 12 × 16 | 0 |
| flatten, dropout 0.3 | 12,288 | 0 |
| linear | 7 (none, 0, 1, 2, 3, 4, 5) | 86,023 |

**Training:**
- **Data:** 3,052 images from 6 recording sessions with this webcam, using both hands and varied lighting.
- **Augmentation:** rotation ±20°, shift and zoom ±10%, mirror, brightness curves, blur, noise and uneven lighting.
- **Method:** cross-entropy loss, Adam (learning rate 0.001), batch 64, 25 epochs, 149 s on an M1.

## Results

| | |
|---|---|
| Locked test session S06 (516 images, scored once) | **92.2%**; per class: none 100, 0 100, 1 86, 2 79, 3 89, 4 92, 5 100 |
| Leave-one-session-out cross-validation | 84.9% (3 and 4 are the weakest) |
| Frames at ≥ 85% confidence (what the lock uses) | 95.7% correct |
| Network pass: Mac (M1) vs UNO Q | 0.34 ms vs 6.7 ms (onnxruntime); identical predictions |
| Live on the UNO Q | 14.9 fps (limited by the camera), ~0.55 s to confirm a digit |
| Lock tests on the board | every correct code opened; every wrong code was rejected |

- **Errors:** almost all are off by one finger.
- **Known limitations:**
  - It reads a blank sheet as "1" at 99.8% (fixed with a contrast gate).
  - It learned a position shortcut: a fist held high in the view reads as "1".
  - It is sensitive to lighting.
  - All the training data is one person's hands.
  - The code is a public melody.

Every number, problem and fix is in [`docs/RESULTS.md`](docs/RESULTS.md); every design choice and its reasons are in [`docs/DECISIONS.md`](docs/DECISIONS.md).

## Folder layout

```
handlock/              the shared package (the Mac and the board run the same preprocessing and lock logic)
  preprocess.py        crop -> grayscale -> resize -> normalize; contrast gate for an empty view
  model.py             FingerCNN
  dataset.py, train.py data loading, augmentation, training loop
  infer.py, portable.py  PyTorch classifier (Mac); ONNX / NumPy classifier, torch-free (board)
  lockfsm.py           the lock's state machine (pure logic, tested)
  matrix.py            13x8 LED-matrix pictures
  hardware.py          simulated hardware (Mac) and the Bridge to the microcontroller (board)
  camera.py            finds the external webcam, never the built-in one
  events.py, midi.py, music.py   lock events over Wi-Fi -> MIDI notes in GarageBand
board/fingerlock/      UNO Q app for Arduino App Lab
  sketch/sketch.ino    MCU: LED matrix, button (D2), servo (D9)
  python/main.py       Linux side: camera -> network -> lock
scripts/               every command-line step (below)
configs/               training, camera box, lock settings, MIDI notes
data/raw/              the images, by session and class (sessions.csv describes them)
models/                trained model: .pt, .onnx, .npz weights, preprocess.json
reports/               metrics and figures (confusion matrices, curves, feature maps)
docs/                  PLAN, DECISIONS, RESULTS, and the stop-motion video prompt
tests/                 unit tests for the lock logic, LED matrix and music mapping
```

## 1. Hardware

- **Webcam:** SK-C201 "Full HD" USB webcam on a stand looking straight down at a white sheet. The same webcam is used for training, testing on the Mac and the board.
- **Arduino UNO Q:** connect it to the **upstream (host) port** of a USB-C hub with power delivery. Plug the webcam into the hub, and a 5 V / 3 A supply into the hub's PD input. Reversed, the power source becomes the USB host and the board can't see the camera.
- **Button:** between D2 and GND. It uses the internal pull-up.
- **Servo (MG995):** signal to D9, with its own 5–6 V supply and a ground shared with the board. Angles: 0° locked, 90° open (`configs/lock.yaml`).

## 2. Setup (Mac)

From the repo root:
```
python3 -m venv .venv
cd midterm2
../.venv/bin/pip install -r requirements.txt
../.venv/bin/python -m pytest
cp configs/lock.example.yaml configs/lock.yaml     # then set your code (3-8 digits from 1-5)
```
`configs/lock.yaml` is git-ignored, so your code stays off GitHub.

## 3. Pipeline

All commands run from `midterm2/`:

| Step | Command |
|---|---|
| Find the webcam | `../.venv/bin/python scripts/list_cameras.py` |
| Place the crop box | `../.venv/bin/python scripts/preview.py` |
| Record a session | `../.venv/bin/python scripts/capture.py --hand right --lighting room` |
| Train (validate on S05) | `../.venv/bin/python scripts/train.py` |
| Cross-validate | `../.venv/bin/python scripts/crossval.py` |
| Final model (all non-test sessions) | `../.venv/bin/python scripts/train.py --final` |
| Test once on S06 | `../.venv/bin/python scripts/evaluate.py --final` |
| Live recognition | `../.venv/bin/python scripts/live.py` |
| Choose a code from accuracy | `../.venv/bin/python scripts/choose_code.py` |
| Lock on the Mac (simulated hardware) | `../.venv/bin/python scripts/lock_app.py` (`--keys` without a webcam, `--midi` for sound) |
| Feature-map figures | `../.venv/bin/python scripts/feature_maps.py` |

## 4. Running it on the UNO Q

```
../.venv/bin/python scripts/export_onnx.py            # model.onnx + parity data
sh scripts/deploy_board.sh                            # over USB (adb)
BOARD=arduino@<board-ip> sh scripts/deploy_board.sh   # or over Wi-Fi (SSH)
../.venv/bin/python scripts/benchmark.py              # Mac side of the Mac vs UNO Q comparison
```

The deploy script assembles the App Lab app from the same `handlock` files the Mac uses, then restarts it. On the board, the webcam is found by its capabilities, not by device number. A "?" on the matrix means no camera; the lock icon means ready. Each attempt is logged to `python/data/attempts.jsonl`, and the image behind each digit to `python/data/snaps/`.

## 5. Playing the tune in GarageBand

1. Open **Audio MIDI Setup → MIDI Studio → IAC Driver** and tick "Device is online" (one time only).
2. Open GarageBand with a Software Instrument track.
3. Run:
   ```
   ../.venv/bin/python scripts/midi_bridge.py --song   # preview the tune, no board needed
   ../.venv/bin/python scripts/midi_bridge.py          # play along with the board's lock over Wi-Fi
   ```

`configs/midi.yaml` maps each digit to a note or chord and holds the board's address.
