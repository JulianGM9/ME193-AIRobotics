# Results log

Accuracy numbers, plots, confusion matrices, timing measurements, and problems we hit with their fixes. Newest entries go at the bottom.

## Phase 0: Planning (2026-11-09)
- Git: everything on `step-counter` is already merged into `main`, and `main` matches origin. Work happens on the `midterm2` branch.
- Reference environment checked: Python 3.13.16, torch 2.14.1, MPS available, OpenCV 5.0.0.

## Phase 1: Environment and camera (2026-11-09)
- Added `pyobjc-framework-AVFoundation` 12.2.2 to the root `.venv` for camera names.
- With the webcam unplugged, `list_cameras.py` lists only `[0] FaceTime HD Camera`, skips it without opening it, and exits with "External 1080p webcam not found". This is the intended refusal.
- With the webcam plugged in, the external camera reports as **`SK-C201`**, at index 0, and delivers 1920×1080. FaceTime is index 1 and is never opened. Index 0 delivering 1080p confirms that the AVFoundation name order matches OpenCV's indices.
- Preview with the SK-C201 at 1280×720: **about 30 fps** on the Mac. Blown-out pixels in the ROI 0–0.1% (the warning threshold is 20%). Covering the lens darkens the preview while the MacBook's camera light stays off, which confirms the external camera is the one in use.
- The ROI changed from a square to 16:9 because a spread hand didn't fit in the 720×720 maximum square (D15).
- The ROI saved now is **temporary**. It must be re-saved once the 1 ft stand is built, before collecting data.

## Phase 2: Data (2026-11-09)
| Session | Hand | Lighting | none | 0 | 1 | 2 | 3 | 4 | 5 | total |
|---|---|---|---|---|---|---|---|---|---|---|
| S01 | right | room | 60 | 60 | 60 | 60 | 120 | 60 | 60 | 480 |
| S02 | left | room | 60 | 60 | 60 | 60 | 82 | 60 | 60 | 442 |
| S03 | right | lamp-side | 60 | 60 | 60 | 60 | 81 | 60 | 60 | 441 |
| S04 | left | dim, sleeve up | 60 | 60 | 60 | 60 | 85 | 60 | 60 | 445 |
| S05 | both | mixed (validation) | 60 | 61 | 61 | 65 | 85 | 63 | 73 | 468 |
| S06 | both | daylight (**test, locked**) | 60 | 87 | 80 | 79 | 99 | 95 | 86 | 586 |
| **all** | | | 360 | 388 | 381 | 384 | 552 | 398 | 399 | **2,862** |

- All six sessions were recorded on 2026-11-09, so S06 is not from a different day as planned. Its lighting was different, though.
- The camera on the stand sees the fingers and part of the back of the hand, not the whole hand. In some images the thumb (in 5) or an outer finger is cut off by the frame edge.

## Phase 3, run 1: baseline (2026-11-09)
Config: `configs/config.yaml` as committed. Trained on S01–S04 (1,808 images), validated on S05 (468). MPS, 30 epochs, 87 s.

- Kept epoch 25. **Validation accuracy 76.7%.** The final training accuracy (on augmented images) was 94%.
- Per class: none 100%, 0 92%, 1 93%, 2 78%, **3 64%**, 4 79%, **5 42%**.

Confusion matrix (rows = true, columns = predicted):
```
       none   0    1    2    3    4    5
 none    60   0    0    0    0    0    0
    0     5  56    0    0    0    0    0
    1     3   0   57    0    0    1    0
    2     0   0   11   51    2    1    0
    3     0   0    0   18   54   10    3
    4     0   0    0    0    3   50   10
    5     0   0    0    0    0   42   31
```

**Analysis**
- Almost every error is off by one finger, and usually it's an undercount: 5→4 (42 images), 3→2 (18), 2→1 (11). The network finds the hand, but miscounts the fingers at the edges.
- 5→4: in most of these images the thumb is a small blob cut off at the frame edge (`reports/figures/mistakes_val.png`).
- S05 ("mixed" lighting) has faint finger-shaped shadows and ghost outlines next to the real fingers, a condition that is rare in S01–S04.
- Train 94% vs. validation 77%: a large gap between seen and unseen sessions. Validation accuracy also bounces ±5% from epoch to epoch, because it is a single session.

Figures: `reports/figures/curves.png`, `confusion_val.png`, `per_class_val.png`, `augmentation_grid.png`, `mistakes_val.png`.

## Phase 4: Live demo (2026-11-09)
- `scripts/live.py`: live prediction, confidence, all 7 softmax bars, held-frames counter, snapshots.
- **Mac inference time: 0.61 ms median per frame** (CPU, M1, batch of 1, 200 runs). The camera runs at about 30 fps, so inference is under 2% of the frame budget.
- Decision after run 1: **raise the stand** so the whole hand, including the thumb, fits in the frame. The S01–S06 data from the low camera will be archived as the "rig 1" baseline and all sessions re-recorded.

## Rig 2: Raised stand (2026-11-09)
- Stand raised so more of the hand fits. The stand's edges now show at the sides of the frame, so the box becomes 4:3 (D23).
- Rig 1 is archived (D24). The baseline to beat is **76.7% validation** (5: 42%, 3: 64%).
- Rig 2 data (4:3 box, 160×120 stored): 2,788 images. S01 447, S02 441, S03 442, S04 441, S05 501, S06 516 (test). Per class: none 360, 0 383, 1 384, 2 390, 3 492, 4 403, 5 376. The whole hand, including the thumb, is now in frame. The hand enters from the top.

### Rig 2, run 1: same settings as rig 1 (4:3 → 128×96 input, 109,575 parameters)
- **Validation on S05: 55.9%** (kept epoch 14, training accuracy 86%, final epoch 94%). Per class: none 38%, 0 78%, 1 69%, 2 45%, **3 18%**, 4 84%, 5 69%. Main confusions: none → 0 (37 of 60), 3 → 4 (56 of 84).
- Figures: `reports/figures/rig2_run1_*.png`.

### Leave-one-session-out cross-validation (20 epochs, no illumination augmentation)
| Held out | Lighting | Accuracy |
|---|---|---|
| S01 | room | 84.3% |
| S02 | room | 87.3% |
| S03 | lamp-side | 66.5% |
| S04 | dim | 89.3% |
| S05 | mixed | 55.9% |

**Finding:** the network generalizes to familiar lighting (84–89%) but not to unfamiliar *uneven* lighting (56–67%). This is a limitation for the write-up.

### Lighting fixes, tested on the hard folds S03 and S05 (20 epochs each)
| Config | S03 | S05 | Mean |
|---|---|---|---|
| baseline (re-run) | 72.4% | 69.5% | 70.9% |
| + illumination augmentation | 79.9% | 68.9% | **74.4%** |
| + CLAHE | 79.0% | 51.5% (none: 0%) | 65.2% |
| both | 78.3% | 62.7% | 70.5% |

- The baseline re-run differs from the first run by +6 to +14 points, so run-to-run noise is large.
- Decision: illumination augmentation on, CLAHE off (D25).

### Rig 2 final model (`--final`: S01–S05, 25 epochs, illumination augmentation)
- 2,272 training images, 111 s on MPS.
- Accuracy on its own (unaugmented) training data: 97.1%, with 4 the weakest (88%: 4 → 3 ×20, 4 → 5 ×19). This only shows that it fits the data. The generalization estimate is the cross-validation below.

### Leave-one-session-out cross-validation with illumination augmentation (30 epochs, `scripts/crossval.py`)
| Held out | Lighting | No illum. aug. (20 ep) | **With illum. aug.** |
|---|---|---|---|
| S01 | room | 84.3% | **90.6%** |
| S02 | room | 87.3% | **88.4%** |
| S03 | lamp-side | 66.5% | **79.9%** |
| S04 | dim | 89.3% | **96.6%** |
| S05 | mixed | 55.9% | **68.9%** |
| **mean** | | 76.7% | **84.9%** |

- Weakest classes when held out: 4 (30–32% on S03 and S05) and 3 (46% on S05). Single-frame accuracy, before the lock's 8-frame confirmation.
- This is the generalization estimate for the final model, which additionally trains on all 5 sessions. Details in `reports/crossval.json`.

### Problem: the camera check failed after the webcam was replugged
- **Symptom:** `capture.py` said "External 1080p webcam not found", even though `list_cameras.py` listed `[1] SK-C201: (1280, 720)`.
- **First suspect:** Photo Booth was open. Quitting it didn't help.
- **Cause:** OpenCV numbers macOS cameras by sorted **uniqueID**, while our name lookup used AVFoundation's listing order. After the replug, AVFoundation listed FaceTime first, but OpenCV still had the SK-C201 (uniqueID `0x1144…`, which sorts before `EAB7A68F-…`) at index 0. So the name "SK-C201" was matched to OpenCV index 1, which is really the FaceTime camera, and that capped at 1280×720.
- **The safety net worked:** the 1080p fingerprint refused the FaceTime camera, so no data was captured from it. That camera was briefly opened during the probe.
- **Fix:** `mac_camera_names()` now sorts by uniqueID, the same way OpenCV does. Index 0 = SK-C201 at 1920×1080, and FaceTime (index 1) is skipped without being opened.

### Rotation robustness (live observation: a 1 was read as 2 until the hand was turned to a "desirable" angle)
Angle probe of the final model: training images rotated by a fixed angle, accuracy per class.
| Class | 0° | ±15° | ±25° | ±35° | ±45° |
|---|---|---|---|---|---|
| 1 | 95% | 87–94% | 65–84% | 58% | 37–58% |
| 3 | 98% | 90–93% | 60–74% | 21–49% | 8–23% |
| 4 | 87% | 79–85% | 66–67% | 37–64% | 28–52% |

Accuracy holds within the ±20° the network was trained on and collapses beyond. A CNN is not rotation-invariant: convolution reuses the same filter at every *position*, so shifts come for free, but a rotated finger is a different pattern. (The `none` row also dropped at ±25°, an artifact: rotating empty paper smears the stand's edge lines.)

Cross-validation with wider augmentation (rotation ±40°, shift and scale ±15%), compared with ±20°/±10%:
| Held out | ±20° | ±40° |
|---|---|---|
| S01 | 90.6% | 88.1% |
| S02 | 88.4% | 88.4% |
| S03 | 79.9% | 78.3% |
| S04 | 96.6% | 89.6% |
| S05 | 68.9% | 60.7% |
| mean | **84.9%** | 81.0% |

- The difference is within run-to-run noise. More importantly, S01–S05 contain mostly upright hands, so this test can't reward rotation robustness: **a validation set only measures what it contains.**
- Next: record S07 with deliberately varied angles, and score ±20° and ±40° final models (both trained on S01–S05) on it.
- Files: `reports/crossval_rot20.json`, `reports/crossval_rot40.json`.

### S07: lock spot, both hands, "varied angles" (780 images: 120 per class, none 60)
In practice the tilts are mostly about ±10–15°.

**Fair test of the rotation range:** final-style models (S01–S05, 25 epochs), scored on unseen S07.
| Augmentation | Seed 0 | Seed 1 |
|---|---|---|
| **rotation ±20°, shift/scale ±10%** | **84.9%** | **90.3%** |
| rotation ±40°, shift/scale ±15% | 70.0% | 73.1% |

- ±20° seed 0 per class: none 100, 0 100, 1 89, 2 100, **3 47** (3 → 2 ×62), **4 66** (4 → 5 ×41), 5 100.
- ±40° wrecked class 4 (0–2%, nearly all → 5). Strong rotation plus scaling can make a 4's tucked thumb look like a 5's. **Augmentation must not create images that look like another class.** Kept ±20°.
- The same configuration varies by 5 points between seeds.

### Final model v2: S01–S05 + S07, ±20°, illumination augmentation, 25 epochs
- 3,052 images, 149 s on MPS.
- Accuracy on its own training data: 97.5%, with 4 the weakest at 89% (4 → 5 ×29, 4 → 3 ×18).

**Phase 4 signed off (2026-11-11):** the live demo recognizes 0–5 "decently well".

## Phase 5: Choosing the code
Pooled held-out cross-validation (`scripts/choose_code.py`, `reports/crossval_rot20.json`: S01–S05, 2,272 images, each scored by a model that never saw its session), plus the unseen S07 test:

| Digit | Held-out accuracy | Misread as | Stand-ins (other gestures read as it) | S07 (seed 0) |
|---|---|---|---|---|
| 1 | 79% | 2 ×48, 0 ×11 | 2 ×8 | 89% |
| 2 | 85% | 3 ×33, 1 ×8 | 1 ×48, 3 ×18 | 100% |
| 3 | 79% | 5 ×39, 4 ×27, 2 ×18 | 4 ×61, 2 ×33 | **47%** |
| 4 | **64%** | 3 ×61, 5 ×48 | 5 ×31, 3 ×27 | 66% |
| 5 | 88% | 4 ×31 | 4 ×48, 3 ×39 | 100% |
| 0 (cancel gesture) | 99% | | | 100% |

- 3 and 4 are weak in both tests, matching the professor's warning about 3. Recommended: build the code from 1, 2 and 5.
- 4 and 3 are also the main stand-ins for 5 and 2, so a code avoiding them also limits look-alike gestures getting in.

**Phase 5 signed off (2026-11-11):** the simulated lock (`scripts/lock_app.py`, SimHardware) opens only for the chosen code on the computer, with the webcam and model v2.

## Final test: S06, scored once (2026-11-11)
Model v2, `scripts/evaluate.py --final`: **92.2%** on 516 images never used for training or for choosing settings.

| none | 0 | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|---|
| 100 | 100 | 86 | 79 | 89 | 92 | 100 |

- Errors are almost all **over-counts by one**: 2 → 3 ×13, 3 → 4 ×8, 4 → 5 ×7, 1 → 2 ×6. The only under-count is 1 → 0 ×5.
- 86% of images get ≥ 85% confidence, and **95.7% of those are correct**. That is why the lock's 8-frame confident hold is much more reliable than single-frame accuracy.
- Figures: `reports/figures/confusion_test.png`, `per_class_test.png`, `mistakes_test.png`.

## Phase 6: Mac vs UNO Q
**Parity:** the same S06 images through PyTorch (Mac) and through ONNX/NumPy on both machines.
- Largest logit difference: 1.4e-4.
- Same prediction on 100% of images, and the same 92.2% on both machines.
- Camera-frame preprocessing (crop, gray, `INTER_AREA` resize) on a synthetic 1280×720 frame: **bit-identical** between OpenCV 5.0 (Mac) and 4.13 (board), with 0 of 19,200 pixels different.

**Speed and resources** (`scripts/benchmark.py`; single image, median):

| | Mac (M1) | UNO Q (QRB2210, 4× A53) | UNO Q / Mac |
|---|---|---|---|
| Network, onnxruntime | 0.34 ms (p95 0.62) | 6.70 ms (p95 7.21) | 20× |
| Network, NumPy fallback | 6.50 ms | 28.39 ms | 4× |
| Preprocessing (stored → input) | 0.22 ms | 1.35 ms | 6× |
| Model load (onnxruntime) | 0.17 s | 0.16 s | |
| Imports (numpy, cv2) | 1.27 s | 0.94 s | |
| Peak memory, benchmark process | 500 MB | 369 MB | |
| S06 accuracy | 92.2% | 92.2% | identical |

- The board is about 20× slower per network pass, but 8 ms of preprocessing and network fits easily in a 30 fps frame (33 ms).
- The hand-written NumPy network is 4× slower than onnxruntime on the board, which uses optimized ARM kernels. It stays as a fallback only.
- Board first start: about 1 minute to compile the sketch and install onnxruntime (20 MB) and numpy. Later starts reuse the cached environment.
- Pending, once the webcam is on the board's hub: live fps, camera grab time, startup time to the first prediction (`data/perf.jsonl`), and a field-of-view check (`data/first_frame.jpg` vs the Mac).

### Live on the UNO Q (2026-11-11, battery through the USB-C hub, fingerlock as the default app)
**Board setup lessons:**
- **Hub orientation:** the board must be on the hub's **upstream** connection and the supply on its PD input. Reversed, the computer or charger becomes the USB host: the Mac saw the webcam, and the board stayed in device mode with no camera.
- **Power:** the hub's supply needs about 5 V / 3 A. A weak battery gave a green power LED but no boot.
- **Webcam device number:** it came up as `/dev/video2` on one boot and `/dev/video0` on another. The app finds it by its 1080p capability, not by index.
- **Camera view:** the board's first frame, cropped, matches the Mac training view (`data/first_frame.jpg`).

**Live performance** (`logs/board_perf.jsonl`, 30 windows of 10 s):

| | Mac (webcam, `lock_app.py`) | UNO Q (`board/fingerlock`) |
|---|---|---|
| Frame rate | ~30 fps | **14.9 fps** median (13.2–15.0) |
| Waiting for a camera frame | — | 54 ms median (MJPG 1280×720 capture and decode; the bottleneck) |
| Preprocessing + network per frame | ~0.6 ms | 13 ms median (p95 up to 56 ms) |
| Time to confirm a digit (8 frames) | ~0.27 s | ~0.55 s |
| Startup | ~2 s to the camera window | 3.9–4.8 s app start → first prediction; ~1 min from power-on |

**Attempts** (`logs/board_attempts.jsonl`, git-ignored):
- **Correct code:** 3 of 3 unlocked, in 12–14 s each.
- **Wrong codes:** 3 of 3 rejected, including one containing a correctly read 3.
- **Timeouts:** 2 attempts timed out with only empty paper seen.
- **Every confirmed digit** matched the hand shown, at a mean confidence of 0.976. Median time per digit, including clearing the paper: 3.7 s.

**Real servo (2026-11-11):** the MG995 on D9, with its own supply and a common ground, opens on the correct code and relocks after 15 s or on the button. The default angles (0° locked, 90° open) needed no tuning. The full lock now runs standalone on the UNO Q: battery, hub, webcam, button, LED matrix and servo, with no computer attached.

## Phase 7: The lock plays a tune
- **Path:** board events over Wi-Fi → `midi_bridge.py` → MIDI → GarageBand.
- **Round-trip delay:** median about 102–115 ms (90th percentile about 107 ms; one way about 50–60 ms). That matches the board's Wi-Fi power-save wake interval of 102.4 ms. The very first ping after connecting took 21.8 s while the link woke up.
- **Problem: the virtual source wasn't heard.** The "Finger Lock" source worked (another process received every note), and GarageBand played it from `lock_app.py`, but not from `midi_bridge.py` started while GarageBand was already open. GarageBand appears to connect only to MIDI sources that exist when it starts.
  - Running the macOS event loop in the bridge didn't help.
  - **Fix:** send through the Mac's built-in **IAC bus**, which is permanent once switched on (Audio MIDI Setup → MIDI Studio → IAC Driver → "Device is online"). It is now the default (`midi.yaml: output: iac`), and GarageBand plays the notes.

## Phase 6 again: the finished box (2026-11-11)
Moving the rig into the built box caused two misreads that the S06 test couldn't have caught. Neither was a port bug: the Mac model gives the same answers on the board's saved images.

**1. The empty box read as "1" at 99.8%.**
- **Effect:** the lock never got past "remove your hand".
- **Cause:** the box's sheet under dim, even light is flatter than any training image. Pixel std: 7.0 in the box; at least 9.9 for training "none"; at least 20.8 for training hands. Per-image normalization stretched its faint wrinkles into strong shapes.
- **Fix:** a contrast gate (D39). A view with std below 12 counts as "none". After the fix, the box reads "none" at 100%.

**2. Fists read as "1".**
- **Effect:** 7 of 7 fists in one attempt were read as 1, at 98–100% confidence.
- **Cause:** the board's saved images (`reports/box_fists_read_as_1.png`) show the fist high in the view, against the top edge. Tested on those images:

  | Edit | Reads 0 |
  |---|---|
  | Rings removed | 0 of 4 |
  | Fist moved 15 px down (of 120) | 3 of 4 |
  | Fist moved 30 px down | 3 of 4; the 4th almost an even split (0.56 for 1 vs 0.44 for 0) |

  Training 1s are a hand high in the view with one finger below it, and training fists sat lower, with the wrist in view. The network partly learned "hand high in the frame = 1": a **position shortcut**, not finger counting.
- **Fix:** hold the fist deeper in the box. Confirmed working. A lasting fix would be training data with fists held high, or more vertical-shift augmentation.

**Limitations (for the write-up):**
- Softmax confidence is not certainty: 99.8% for a blank sheet.
- The model depends on scene contrast and on where the hand sits in the view, not only on finger shape.
- A scene change (lighting, surface, hand position) needs new data.

**Tooling:** the board now saves the image behind every confirmed or deleted digit to `data/snaps/` (newest 200 kept), so any misread can be diagnosed this way.
