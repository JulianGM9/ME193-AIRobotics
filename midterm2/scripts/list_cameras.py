"""List every camera macOS sees and show which one is the external webcam (Phase 1).

Run from midterm2/:
  ../.venv/bin/python scripts/list_cameras.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from handlock.camera import PROBE_H, PROBE_W, CameraError, find_external, load_rig, survey


def main():
    names, cams = survey()
    print(f"{'index':>5}  {'name':<32} {'size at 1920x1080 request':<26} verdict")
    for c in cams:
        if c.max_size is None and "facetime" in c.name.lower():
            size, verdict = "-", "built-in: never used"
        else:
            size = "no frames" if c.max_size is None else f"{c.max_size[0]}x{c.max_size[1]}"
            verdict = "1080p capable" if c.max_size == (PROBE_W, PROBE_H) else "not 1080p"
        print(f"{c.index:>5}  {c.name:<32} {size:<26} {verdict}")

    rig = load_rig()
    print(f"\nSaved camera name (configs/camera.json): {rig['name']!r}")
    try:
        cam = find_external(rig["name"])
        print(f"-> using [{cam.index}] {cam.name}")
    except CameraError as e:
        print(f"-> no usable webcam: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
