# Plan: Hand-Gesture Neural Network Lock

Approved 2026-11-09 (Phase 0). **Updated for rig 2:** the box shape is chosen per rig (4:3 default, D23), so the 16:9 sizes below are rig 1's; see DECISIONS.md D23 for the 4:3 shapes. Soft deadline: Tue 2026-11-10 night. Hard deadline: Thu 2026-11-12 morning.
Why each choice was made: [DECISIONS.md](DECISIONS.md). Numbers and problems: [RESULTS.md](RESULTS.md).

## System

**Computer version (Phases 1–5)**
```
"Full HD webcam" ──USB──▶ Mac
  │ 1280×720 frame
  ▼
preprocess.py:  crop fixed 16:9 ROI → grayscale → resize 128×72 → per-image normalize
  │ tensor 1×1×72×128 (N×C×H×W)
  ▼
FingerCNN (PyTorch, MPS/CPU) → 7 logits → softmax → (class, confidence)
  │
  ▼
lockfsm.py (state machine) ──▶ SimHardware: on-screen LED matrix, servo gauge
  ▲
  └── SPACE key = button
```

**UNO Q version (Phase 6)**
```
"Full HD webcam" ─USB-A─▶ Arduino USB-C hub ◀── USB-C PD supply (5 V / 3 A)
                               │ USB-C
                               ▼
┌──────────────── UNO Q ──────────────────────────────────────────────┐
│ Linux side (QRB2210, Python in App Lab's container)                  │
│   OpenCV capture → SAME preprocess.py → model.onnx (onnxruntime)     │
│   → SAME lockfsm.py → BoardHardware ──Bridge (RPC over UART)──┐      │
│ MCU side (STM32U585 sketch)                                   ▼      │
│   button (INPUT_PULLUP) ──Bridge.notify("button")──▶ Linux           │
│   Bridge.provide("show")  → built-in 13×8 LED matrix                 │
│   Bridge.provide("servo") → PWM pin → MG995 signal                   │
└──────────────────────────────────────────────────────────────────────┘
MG995 power: separate 5–6 V ≥ 2 A supply (or motor-driver board), common ground, 470–1000 µF cap.
```
The state machine talks to a `Hardware` interface, so the same logic runs on the Mac (SimHardware) and the board (BoardHardware).

## Folder layout
```
configs/config.yaml   camera, capture res, ROI, image size, classes, training hyperparameters
configs/lock.yaml     unlock code (chosen in Phase 5), N frames, threshold, timeouts
handlock/             camera, preprocess, dataset, model, train, lockfsm, hardware
scripts/              list_cameras, preview, capture, train, evaluate, live, lock_app,
                      export_onnx, parity_check, benchmark
data/raw/<session>/<class>/*.png  + data/sessions.csv
models/               model.pt, model.onnx, preprocess.json
reports/figures/      curves, confusion matrix, augmentation grid, samples
logs/attempts.jsonl   every unlock attempt
board/handlock/       App Lab app (sketch/ + python/)
docs/                 PLAN, DECISIONS, RESULTS
tests/
```
Python: the repo-root `.venv` (Python 3.13, torch 2.14.1 with MPS, OpenCV 5.0.0).

## Classes (7)
`none` (empty paper), `0` (closed fist), `1`, `2`, `3`, `4`, `5`.
Finger conventions (palm down, hand entering from the same edge):
- 1 = index
- 2 = index + middle
- **3 = index + middle + ring**
- 4 = index through pinky, thumb tucked
- 5 = all fingers

## Data
- About 300 images per class (about 400 for `3`). Captured with a burst key at about 5 fps while the hand moves slowly.
- Stored as 192×108 grayscale PNG (16:9, matching the ROI), about 25 MB in total, committed to git. The model input is 128×72.

| Session | Hand | Lighting | Split |
|---|---|---|---|
| S01 | Right | Room lights | train |
| S02 | Left | Room lights | train |
| S03 | Right | Side desk lamp | train |
| S04 | Left | Dim, sleeve up | train |
| S05 | Both | Mixed | **validation** |
| S06 | Both | Different time of day | **test, locked, scored once** |

The split is by session, never by image, because burst frames are near-duplicates. Each image is tagged with `person` and `hand`, so other people's sessions can be added later.

## Model: FingerCNN (88,071 parameters)
| Layer | Output (C×H×W) | Params |
|---|---|---|
| Input | 1×72×128 | 0 |
| Conv 5×5, 1→16, pad 2 + ReLU | 16×72×128 | 416 |
| MaxPool 2 | 16×36×64 | 0 |
| Conv 3×3, 16→32, pad 1 + ReLU | 32×36×64 | 4,640 |
| MaxPool 2 | 32×18×32 | 0 |
| Conv 3×3, 32→64, pad 1 + ReLU | 64×18×32 | 18,496 |
| MaxPool 2 | 64×9×16 | 0 |
| Flatten + Dropout 0.3 | 9,216 | 0 |
| Linear 9216→7 | 7 | 64,519 |

Training:
- Loss: cross-entropy. Optimizer: Adam, learning rate 1e-3. Batch size 64, about 30 epochs.
- Augmentation: rotation ±20°, shift ±10%, scale ±10%, horizontal flip, brightness/contrast jitter.

## Lock state machine
```
IDLE ─button─▶ WAIT_CLEAR(k) ─"none" ×5 frames─▶ READ_DIGIT(k) ─held─▶ DIGIT_OK(k)
  k<3 → k+1 → WAIT_CLEAR;  k==3 → CHECK → UNLOCKED (servo open; button or 15 s → relock → IDLE)
                                       └→ FAIL (2 s) → IDLE; 3 fails in a row → LOCKOUT 30 s, doubling
Timeout (10 s per digit, 30 s total) or a confirmed fist (0) → cancel → IDLE
```
- **Digit confirmed:** the same class on top for N = 8 consecutive frames, each with softmax ≥ 0.85. Both values are tunable in `lock.yaml`.
- **Feedback:** the lock never says which digit was wrong.
- **Logging:** every attempt goes to `logs/attempts.jsonl`.
- **The code:** chosen in Phase 5 from per-class accuracy.

## Computer-phase I/O
- Start with the on-screen simulation (SPACE = button).
- Option B, where the Mac runs vision and the UNO Q is remote I/O over MQTT, will be decided after we see how good the model is.
- The board is not used until the computer version is signed off.

## UNO Q deployment (Phase 6)
**Model export:** `torch.onnx.export` produces `model.onnx`, along with `preprocess.json`.

**Inference on the board,** in order of preference:
1. onnxruntime
2. plain NumPy forward pass using weights from an `.npz` file
3. CPU-only torch

**Checks:**
- Parity: run the S06 images through both PyTorch on the Mac and ONNX on the board. The logits must match to about 1e-4.
- Benchmarks, on both the Mac and the UNO Q: ms per inference, fps, startup time, S06 accuracy, memory.

## Risks
| # | Risk | Mitigation |
|---|---|---|
| R1 | Webcam not reachable from App Lab's Python container | Test first thing in Phase 6. Fallback: v4l2 capture. |
| R2 | onnxruntime or OpenCV won't install on the board | NumPy-only inference. |
| R3 | No Servo library on the UNO Q core | Hand-timed PWM pulses. |
| R4 | Schedule. The stand isn't built yet. | Build it Monday night. A fixed temporary rig is OK if it never moves. |
| R5 | 3 gets confused with 2 and 4 | Extra 3 data, check the confusion matrix, choose the code to avoid it. |
| R6 | Only one person's hands | Listed as a limitation. Sessions are tagged by person. |
| R7 | Auto-exposure drift on white paper | Per-image normalization, brightness augmentation, lock exposure if possible. |
| R8 | macOS camera index order, iPhone Continuity Camera | Select the camera by name and verify its resolution. Turn off Continuity Camera. |
| R9 | 2 GB vs 4 GB RAM | The model is about 350 KB. Check with `free -h`, or the SKU: ABX00162 = 2 GB, ABX00173 = 4 GB. |
| R10 | MG995 takes 3.3 V logic and needs high current | Separate supply with common ground. Test the 3.3 V signal. Use a level shifter if needed. |

## Timeline
| When | Work |
|---|---|
| Mon night | Phase 1 (environment, camera) and Phase 2 (capture tool). Build the stand. Collect S01–S03. |
| Tue | Collect S04–S06. Phase 3 (training), Phase 4 (live demo), Phase 5 (lock on the computer). |
| Wed | Phase 6 (UNO Q), Phase 7 (small extension), Phase 8 (video prompt). |
| Thu morning | Buffer. |
