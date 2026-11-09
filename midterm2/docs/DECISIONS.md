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
