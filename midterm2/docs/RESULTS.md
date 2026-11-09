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
