# Design decisions

Each entry gives what we chose, why, and what else we considered. Newest entries go at the bottom.

## Phase 0: Planning (2026-11-09)

**D1. Seven classes: `none`, `0`–`5`.** The professor used 6 classes (0–5). We added `none` for an empty surface.
- Softmax always picks one of its classes, so without a `none` class an empty frame would be forced into one of the digits.
- The lock needs "hand gone" to separate digits, so that 2-2-5 is three entries and not one held 2. It also needs it to know when a hand has arrived.
- `0` is a closed fist, and a confirmed fist cancels the current attempt.

**D2. Left/right hands: horizontal-flip augmentation, not a left/right detector.**
- Seen from above, a mirrored left hand looks like a right hand. Detect-then-mirror would need a second classifier or a thumb heuristic, whose errors would pile on top of the CNN's. The thumb is also hidden in 0 and ambiguous in 1 and 2.
- A random flip during training gets the same benefit for one line of code and nothing at inference time.
- We still collect both hands, because real left hands aren't perfect mirror images.

**D3. Finger conventions.**
- 3 = index + middle + ring (only this way, which keeps the class consistent and is stricter, which suits a lock).
- 4 = index through pinky, thumb tucked.
- Palm down, with the hand entering from the same edge.

**D4. Preprocessing: fixed square ROI → grayscale → 96×96 → per-image normalization.**
- **Grayscale:** a hand on white paper is a shape problem, and grayscale ignores the color of the light.
- **96×96:** about 2.6 mm per pixel, so the gaps between fingers survive. At 64×64 they start to blur, which would hurt 3.
- **Per-image normalization:** cancels auto-exposure differences between the Mac and the board.
- **Storage:** images are saved at 128×128 so the model's input size can change later without re-collecting.
- **One file:** all preprocessing lives in `preprocess.py`, which uses numpy and cv2 only and is shared by the Mac and the board.

**D5. Split by capture session, not by image.** Burst frames 0.2 s apart are near-duplicates. A random split would leak near-copies into the test set and inflate accuracy.
- S05 = validation.
- S06 = locked test set, scored once at the end.

**D6. Architecture: 3 conv layers (5×5→16, 3×3→32, 3×3→64), each followed by ReLU and a 2×2 max pool, then dropout and Linear 9216→7. 88,071 parameters.**
- Follows the professor's recipe of 3 conv layers with pooling, then 1 linear layer.
- Spatial size halves and channels double at each stage.
- Each final cell's receptive field is 24×24 px, about the size of a finger.
- Dropout sits before the linear layer because that layer holds 73% of the parameters.
- Considered: a hidden layer of 64 units (590k params, more overfitting) and global average pooling (fewer params, but it loses where things are). Kept the professor's simpler design.

**D7. Loss and optimizer: cross-entropy with Adam, learning rate 1e-3.**
- Cross-entropy because this is classification: we want a probability for each class, not a number on a line. Under mean squared error, "3" would count as closer to "4" than to "1", which is meaningless for categories.
- Adam because it adapts the step size for each weight, so it needs less learning-rate tuning than plain SGD on a tight schedule.

**D8. Confirming a digit: the same class for 8 consecutive frames, each with softmax ≥ 0.85.** One confident frame is not enough, because the transitions while the hand moves are noisy. Both values are tunable in `lock.yaml`.

**D9. Computer-phase I/O: on-screen simulation behind a `Hardware` interface.** It's the fastest way to test the logic. MQTT remote I/O (option B) will be decided after the model works. Nothing runs on the board until the computer version is signed off.

**D10. Deployment: ONNX + onnxruntime on the board.** Fallback: a NumPy forward pass. Training happens only on the Mac, as the professor requires.

**D11. Hardware power.**
- The webcam goes through the Arduino USB-C 8-in-1 hub, which needs a 5 V / 3 A PD supply at its PD input.
- The MG995 gets its own 5–6 V ≥ 2 A supply (possibly via a motor-driver board), with shared ground and a capacitor. Never the board's 5 V pin.

**D12. Environment: reuse the repo-root `.venv`.** It already has torch 2.14.1 (MPS verified) and OpenCV 5.0.0 from the step_counter project. Patterns reused from that project:
- automatic device selection (MPS or CPU)
- YAML config
- a locked test set
- the board/ app layout
- the Bridge RPC between the board's two halves

## Phase 1: Environment and camera (2026-11-09)

**D13. The webcam is identified by three checks, never by a hard-coded index.** OpenCV on macOS only has indices, and they can reorder. `handlock/camera.py` requires:
- the AVFoundation name is not FaceTime (FaceTime cameras are never opened, not even to probe them);
- the camera delivers 1920×1080 (the M1 FaceTime camera tops out at 1280×720);
- no iPhone / Continuity Camera is connected.

Once a camera is confirmed, its name is saved in `configs/camera.json`, and every later run requires that exact name. Considered: a hard-coded `index=1`, rejected because it fails silently when macOS reorders the cameras.

**D14. Capture at 1280×720 and store the ROI at 128×128.** The square ROI (about 600 px) is far larger than what we store, so 1080p would add nothing but decode cost, which matters on the UNO Q. Shrinking uses `INTER_AREA`, which averages pixels instead of skipping them, so thin finger gaps don't alias. The ROI is set live in `scripts/preview.py` and saved to `configs/camera.json`, alongside the camera name, as the "rig calibration".

**D15. The ROI and the model input are 16:9 rectangles, not squares (this replaces the sizes in D4 and D6).** In a 1280×720 feed the largest square is 720×720, and a spread hand plus wrist didn't fit in it. A 16:9 box uses the whole sensor and matches the hand's shape when the fingers point along the long side.
- The ROI is stored as [x, y, w, h] with h always w·9/16, and is shown in the preview at 192×108.
- The model input is 1×72×128. It halves cleanly 3 times to 64×9×16 = 9,216, the same flatten size as the 96×96 square plan, so the linear layer and the total (88,071 parameters) are unchanged.
- Trade-off: about 3 mm per pixel instead of 2.6 mm if the box covers about 38 cm. Fingers are still about 5–6 px wide. Images are stored larger than the model input, so the resolution can be raised later without re-collecting.

## Phase 2: Data collection tool (2026-11-09)

**D16. The camera sees only part of the hand, and that's OK.** The network learns what the training data shows. Requirements: the fist must be clearly in frame, the thumb must be visible for 5 (it's the only difference from 4), and insertion depth varies by about ±3 cm during collection.

**D17. Store raw grayscale pixels (0–255) and normalize later, in `to_input()`.** Keeping the raw data means preprocessing can change without re-collecting. The normalization is **per-image** (x − mean) / std, which matches the m & b exercise: ∂L/∂m = error·x, so raw pixels up to 255 would make the weight gradients about 255× larger than the bias gradients, and no single learning rate would suit both. Per-image (not dataset-wide) also cancels brightness differences between sessions, and between the Mac and the UNO Q.

**D18. Capture by toggling, not by holding a key.** OpenCV gives no key-release events, and the OS key repeat pauses before it starts, so holding a key would save in uneven bursts. Press a class key to start, Space to stop, with an automatic stop at 60. Saves 5 images/s, because at 30 fps neighbouring frames are near-identical, so faster saving adds files without new information. `u` undoes the last burst, because a mislabeled burst is the most harmful kind of data error.

**D19. Per-session targets: 60 images per class, 80 for `3`.** Over 6 sessions that's about 360 per class (about 480 for 3), with about 240 per class in the 4 training sessions. One session is about 90 s of recording.

## Phase 3: Model and training (2026-11-09)

**D20. Plain per-image normalization, with no contrast floor.** Measured per-image contrast (std at 128×72): none ≈ 15, 0 ≈ 29, 1 ≈ 26, 2 ≈ 31, 3 ≈ 35, 4 ≈ 38, 5 ≈ 40. Contrast rises with the finger count, so it is a shortcut cue. Lighting also changes contrast, so the shortcut would break under new light. Normalization removes the cue and forces the network to learn shapes.

**D21. Augmentation runs on the stored uint8 image, training set only.**
- Rotation ±20°, shift ±10%, scale ±10%, with `BORDER_REPLICATE` so fingers at the bottom edge continue naturally.
- Horizontal flip p = 0.5 (D2).
- Gamma 0.7–1.4, not brightness/contrast: a·x + b is cancelled exactly by per-image normalization (checked by a unit test).
- Gaussian blur p = 0.2 and pixel noise σ = 3.

**D22. Keep the epoch with the lowest validation loss.** Loss is smoother than accuracy on a 468-image validation set. The final epoch isn't automatically the best, because validation performance bounces around.

## Rig 2: Raised stand (2026-11-09)

**D23. The box shape is chosen per rig: 4:3 (default), 1:1 or 16:9.** With the stand raised, the stand's edges show at the sides of the 16:9 frame, so a squarer box is needed to exclude them. `r` in `preview.py` cycles the shape, and it is saved in `configs/camera.json` together with the box. Sizes (stored → network input → after 3 pools → total parameters):

| Shape | Stored | Input | After 3 pools | Parameters |
|---|---|---|---|---|
| 4:3 | 160×120 | 128×96 | 64×12×16 | 109,575 |
| 1:1 | 128×128 | 96×96 | 64×12×12 | 88,071 |
| 16:9 | 192×108 | 128×72 | 64×9×16 | 88,071 |

Only the linear layer depends on the size (one weight per flattened value). The conv filters are the same for any image size. The shape travels with the data:
- `sessions.csv` records each session's shape and box;
- training infers the shape from the stored images and refuses to mix shapes;
- `model.pt` stores its input size;
- `live.py` takes its preprocessing sizes from `preprocess.json` and refuses a box shape that differs from the model's.

**D24. Rig 1 is archived, not deleted.** `data/archive/rig1/`, `models/rig1/`, `reports/rig1/` and `configs/rig1/` hold the low-camera data, model (76.7% validation) and figures, as the "before" baseline for the write-up. Rig 2 sessions start again at S01, so `config.yaml`'s split (S01–S04 train, S05 validation, S06 test) still applies.

**D25. Illumination augmentation on (p = 0.7, ±40%), CLAHE off.** Cross-validation showed the network fails mainly under lighting it hasn't seen: held-out lamp-side S03 and mixed S05 scored 55–72%, while room/dim sessions scored 84–89%. Per-image normalization fixes overall brightness, but not *uneven* light. Two fixes were tested on the S03 and S05 folds:
- **Random smooth light fields** (gradient plus a soft blob): 70.9% → 74.4% mean. Kept.
- **CLAHE** (local contrast equalization, OpenCV): 65.2%, with S05 `none` dropping to 0%. Stretching contrast tile by tile amplifies noise and faint shadows on blank paper until it looks like skin. Rejected. The switch stays in `config.yaml` (`preprocess.clahe`) and in `preprocess.json`.

**Caution:** identical configurations varied by ±7–14% between runs (S05 baseline: 55.9% vs 69.5%), because of random augmentation, batch order and starting weights. A single run is not a precise measurement, and only differences larger than this are trusted.

**D26. The final model trains on S01–S05 for a fixed 25 epochs (`scripts/train.py --final`).** Validation's job was choosing settings. After that, the deployed model benefits most from seeing every lighting condition, especially S05's. With no validation set to pick an epoch, it uses a fixed count: cross-validation's best epochs were 14–20, and augmentation makes overshooting cheap. Its generalization estimate is the leave-one-session-out cross-validation (`scripts/crossval.py`). S06 remains the one-time final test.

**D27. Rotation augmentation stays at ±20° (shift/scale ±10%).** ±40° looked equal in cross-validation, which can't reward it, but on the unseen lock-spot session S07 it lost 15–17 points and destroyed class 4. S07 joins the training sessions (`config.yaml`), because it is recorded where the lock will be used.

## Phase 5: The lock on the computer (2026-11-11)

**D28. The code is chosen from held-out per-class accuracy, and kept out of git.** `scripts/choose_code.py` pools the five cross-validation folds (every image scored by a model that never saw its session). It shows each digit's accuracy, what it is misread as, and its *stand-ins*: other gestures read as that digit. Each matters differently:
- Low accuracy for a digit means **false rejects**: you fail to open your own lock.
- Many stand-ins mean **false accepts**: someone showing a 4 might pass a 5.

1, 2 and 5 are the reliable digits; 3 and 4 are the weak ones (RESULTS.md). There's a trade-off: restricting the code to three digits shrinks the code space from 5³ = 125 to 3³ = 27, which the lockout (D31) has to make up for.

The real code lives in `configs/lock.yaml`, which is git-ignored, as is `logs/`, because a successful attempt's log contains the code. `configs/lock.example.yaml` is committed. Hashing the code would be pointless: with only 125 possible codes, anyone could try them all against the hash instantly.

**D29. LED-matrix pictures are numpy arrays (`handlock/matrix.py`), 13×8.**
- Rows 0–5 show an icon or a digit.
- Row 6 is a hold bar, filling as the current prediction is held.
- Row 7 has three pips for code progress.

The Mac simulation draws exactly these arrays. In Phase 6, the Linux side sends the same arrays over the Bridge to the sketch, so the board shows the same thing.

**D30. The state machine is pure logic with time passed in, and talks to a `Hardware` interface (`show`, `servo`, `button`).**
- `lockfsm.py` imports no camera, torch or OpenCV, so it runs unchanged on the UNO Q.
- Because `step(now, label, confidence, button)` receives the time as an argument, the tests replay whole attempts, including 30 s timeouts and 60 s lockouts, in about a second (`tests/test_lockfsm.py`, 10 tests).
- `SimHardware` draws the matrix and an MG995 gauge that turns at the servo's real speed, about 300°/s. `BoardHardware` follows in Phase 6.

**D31. Lock policy:**
- **Button:** starts an attempt; cancels an attempt in progress; relocks early when open.
- **Before each digit,** the empty paper must be seen for 5 confident frames. So one hand held still can't count twice, and the moment of changing fingers is never read.
- **A digit** is confirmed by the same class on top for 8 consecutive frames, each at ≥ 0.85 (D8). One shaky frame restarts the count.
- **A held fist (0) cancels.** 0 is the most reliable class (99%) and can never be part of a code.
- **All three digits are always read before the verdict,** and the lock never says which digit was wrong. Otherwise someone could find the code one digit at a time: at most 5 + 5 + 5 tries instead of 125.
- **Timeouts:** 10 s per digit and 30 s total. A timeout or cancel doesn't count as a wrong code, since it reveals nothing.
- **Lockout:** 3 wrong codes in a row trigger a 30 s lockout. Each further lockout doubles (60 s, 120 s, …) until the right code is entered. Brute-forcing 125 codes would take hours instead of minutes.
- **Unlocked:** the servo opens for 15 s, or until the button is pressed.
- **Logging:** every attempt is appended to `logs/attempts.jsonl`, with each digit's mean/min confidence, time taken and the classes seen while reading it.
- All timings are in `lock.yaml`.
- **Known gap:** restarting the app clears the lockout counter. On the board, the app runs permanently and has no keyboard.

## Phase 6: UNO Q port (2026-11-11)

**What the board offers** (checked on it, not from memory):
- 4 GB RAM (3.6 GiB usable, so R9 is gone), 4 cores (aarch64).
- Python 3.13 in App Lab's container, image `python-apps-base:0.12.0`, which already has numpy 2.5 and OpenCV 4.13.
- onnxruntime 1.31.1 installed from `requirements.txt` at the app's first start.
- The container bind-mounts `/dev`, allows video devices (char major 81) and adds group `video`, so a USB webcam is usable (R1).
- The Servo library 1.3.0 lists the `zephyr` architecture, and the sketch compiled with it (R3).

**D32. Deployment = ONNX + the Mac's own files.**
- `scripts/export_onnx.py` writes `model.onnx` (430 KB, opset 17, dynamic batch), `model.npz` (raw weights for the NumPy fallback) and `parity_s06.npz` (PyTorch's logits for every S06 image).
- `handlock/portable.py` runs either version without torch.
- `scripts/deploy_board.sh` assembles the app from the same `preprocess.py`, `lockfsm.py`, `matrix.py`, `camera.py` and `hardware.py` the Mac uses, plus `board/fingerlock/` (only `main.py`, the sketch and metadata). It pushes with adb, or over SSH with `BOARD=arduino@<ip>`, and restarts the app with `arduino-app-cli`.
- So there is one copy of every rule: preprocessing and lock logic can't drift between the Mac and the board.

**D33. The MCU only executes; Linux decides.**
- The sketch provides `show(104-char bit string)` and `servo(deg)`, and sends `button(n)`, debounced 30 ms, on D2 with a pull-up.
- The servo signal is on D9. The MG995 needs its own 5–6 V supply with a common ground (D11).
- Python uses `Bridge.notify`, which doesn't wait, so the camera loop never blocks on the MCU. It re-sends the frame and the angle every 2 s, in case the MCU restarted.
- Until Linux talks, the matrix shows four corner dots: MCU alive. "?" means the webcam is missing (the app keeps retrying).

**D34. Mac vs UNO Q comparison method.** `scripts/benchmark.py` is torch-free and runs unchanged on both machines:
- the same 516 S06 images and the same `model.onnx`/`model.npz`;
- single-image latency, because that is what the live loop does.

Live fps and startup time on the board come from the app's own `data/perf.jsonl`.

Linux V4L2 replaces AVFoundation: the webcam is the only `/dev/video*` that delivers 1920×1080. The board's `qcom-venus` encoder and decoder are skipped. The camera runs in MJPG at 1280×720.

**D35. While entering the code, the matrix shows the digits entered so far** (user request after the first board test).
- **Layout:** three 3×5 slots at columns 1–3, 5–7 and 9–11, each directly above its progress pip.
- **The current slot** shows "-" while waiting for empty paper, then the live reading: a digit, or "?" when the network isn't confident.
- **Unchanged:** the full-width hold bar (row 7) and the pips (row 8).
- **Pips:** an in-progress pip is now `#.#` instead of one middle LED, because a lone LED read as the "?"'s dot, misplaced.
- **Security:** showing the entered digits tells an onlooker nothing they couldn't see from the hand itself, and the lock still never says which digit was wrong (D31).

## Phase 7: Extension, the lock plays a tune (2026-11-11)

**D36. Confirmed digits play notes in GarageBand, so the code is a melody.**
- **Path:** board → Wi-Fi → Mac → MIDI → GarageBand.
- **Events:** `lockfsm.Lock` reports start, digit, end and lockout through an `events` callback. The board's `EventServer` (TCP port 5005, opened in `app.yaml`) sends them as JSON lines. Each listener has its own queue and thread, so a slow or vanished Mac can't stall the camera loop, and the lock works the same with no Mac at all.
- **Mac:** `scripts/midi_bridge.py` turns the events into notes using `configs/midi.yaml`. A digit maps to any note or chord, by name (C4, F#4, …), in any order, which leaves room for the Minecraft-song stretch goal. The default is C major pentatonic: 1–5 = C D E G A, where every combination sounds pleasant. Only confirmed digits make a sound (the user's choice).
- **Testing:** `lock_app.py --keys --midi` plays the same notes from the Mac simulator.
- **MIDI on macOS:** CoreMIDI called directly through `ctypes` (`handlock/midi.py`) creates a virtual source, "Finger Lock", which GarageBand uses automatically.
  - `python-rtmidi` has no wheel for Python 3.13.16, and building it needs a C++ compiler that isn't installed.
  - pyobjc's CoreMIDI wrapper lacks `MIDIReceived`.
- **Why the board serves and the Mac connects:**
  - Mac → board connections are already known to work on this network (SSH).
  - It needs no public MQTT broker: no third party, and no extra delay.
- **Measured round trip:** about 102 ms median (90th percentile 107 ms, minimum 10 ms). The board's Wi-Fi power saving is on, and the radio wakes once per beacon interval (102.4 ms), so a message waits up to one interval. The delay is steady enough for melodies. Turning power saving off needs root (`iw dev wlan0 set power_save off`).
- **Security note:** playing each digit aloud broadcasts the code to anyone listening. It's an audio side channel, like watching the hand or the matrix.

**D37. Codes can be 3–8 digits** (user request, so the code can be the song's 8 notes).
- **Lock:** `lockfsm` reads `len(code)` digits before the verdict.
- **Total timeout:** defaults to `digit_timeout × length` (`total_timeout: null`): 30 s for 3 digits, 80 s for 8.
- **Matrix:**
  - The three 3×5 slots show the last two entered digits plus the current one, scrolling left as the code goes on.
  - The bottom row becomes one LED per digit, lit once entered: with a gap between LEDs up to 7 digits, side by side for 8 (8 with gaps would need 15 columns).
  - 3-digit codes keep the 3-LED pips.
- **Trade-offs:**
  - **Security:** 5⁸ = 390,625 codes instead of 125.
  - **Reliability:** every digit is another chance to be misread. At about 3.7 s per digit (live median), an 8-digit code takes about 30 s to enter.

**D38. The code is the first two measures of C418's "Minecraft".** The user transcribed 5 sounds (A–E) in the order A B C D A B C E.
- **Mapping:** the three sounds that appear twice go on the most reliable digits; the two that appear once take the weak digits, which the song can't avoid, since 5 sounds need 5 digits.
  - A (C#3 F#4 A#4) → 5
  - B (G#4) → 2
  - C (F#3 D#4) → 1
  - D (A#3 F#4) → 4
  - E (C#4) → 3
- **Sound:** notes ring for 1.5 s, so the chords sound fuller.
- **Preview:** `midi_bridge.py --song` plays the code as a tune.
- **Security:** a code that is a well-known melody, with its note-to-digit mapping in a public repo (`configs/midi.yaml`), is guessable by anyone who knows the song. And each digit is played aloud as it is entered. Fine for a demo; for real security the mapping would be private and the lock silent.

**D39. A contrast gate calls a near-blank view "none"** (Phase 6 fix, 2026-11-11).
- **Problem:** In the finished box, the board read the empty sheet as "1" at 99.8%, so the lock never left "remove your hand" and timed out. The Mac model gave the same answer on the board's saved frame, so this was not a port bug. The new sheet under the box's dim, even light is flatter than anything in training. Pixel std of the stored image: 7.0 on the board; at least 9.9 for training "none"; at least 20.8 for training hands. Per-image normalization (D17) scales every image to std 1, so faint wrinkles become strong shapes the network never saw. Softmax is confident anyway: high confidence is not the same as knowing.
- **Decision:** If the stored image's std is below `BLANK_STD = 12`, skip the network and return "none" (`preprocess.is_blank`). This applies in both classifiers, so the Mac and the board behave the same.
- **Why 12:** It is above the empty box (7) and well below every hand in the dataset (20.8 or more).
- **Alternatives:**
  - Change the lighting or flatten the sheet: free, but fragile.
  - Capture a new session at the box and retrain: the real fix for a changed scene, but about 45 minutes.
  - Add an explicit "unknown" class: needs data we don't have.
- **Risk:** In the box's dim light, a hand could also fall below 12 and be ignored. Check that digits still register. If they don't, lower the threshold or capture S08.

**D40. No automatic timeout; the button cancels an attempt** (2026-11-11). At the user's request, an attempt now waits as long as needed. It ends only when the code is complete (unlock or wrong code), when a fist is held, or when the button is pressed.
- **Why:** with 8 digits and a rig that is still being tuned, the 10 s-per-digit timeout ended attempts that were going fine. The button is a deliberate, reliable way to cancel.
- **How:** `digit_timeout` now defaults to `null`, meaning no timeout. Setting a number in `lock.yaml` turns timeouts back on (`total_timeout` still defaults to `digit_timeout × length`).
- **Trade-off:** a walked-away attempt stays open, and the next person continues it. That doesn't help an attacker, because every digit is still read before the verdict, and a wrong code still counts toward the lockout.

**D41. A held fist deletes the last digit instead of cancelling** (2026-11-11, replaces "a fist cancels" from D1/D29). The user asked for a way to undo a misread digit without starting an 8-digit code over.
- **How:** while a digit is being read, 8 confident fist frames remove the last confirmed digit. The lock then waits for an empty view before reading the replacement. With nothing entered yet, a fist does nothing.
- **Cancelling:** the button is now the only cancel (D40).
- **Record:** the attempt log records the deleted digits (`"deleted"`), and a `delete` event goes to listeners. GarageBand plays no note for it.
- **Security:** no change. The verdict still comes only after a full code, so deleting reveals nothing about which digits were right. 0 still can't be part of a code.
