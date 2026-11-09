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
