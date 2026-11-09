"""Collect training images from the external webcam (Phase 2).

Run from midterm2/:
  ../.venv/bin/python scripts/capture.py --hand right --lighting room            # new session (next S##)
  ../.venv/bin/python scripts/capture.py --session S01                           # continue S01

Keys (click the window first):
  0-5      start recording that finger count      n   start recording "none" (empty paper)
  Space    stop recording                         u   undo (delete) the last burst
  q / Esc  quit

While recording, 5 images/s are saved; each burst stops itself after --burst images.
Keep the hand moving slowly: shift it, rotate it a little, change the finger spread and how deep it comes in.
"""
import argparse
import sys
import time
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from handlock.camera import find_external, load_rig, open_capture
from handlock.data import CLASSES, RAW, add_session, class_files, counts, next_session_id, read_sessions
from handlock.preprocess import crop_roi, stored_size, to_stored

SAVE_EVERY_S = 0.2
TARGET = {c: (80 if c == "3" else 60) for c in CLASSES}  # per session
KEY_TO_CLASS = {ord(c): c for c in "012345"} | {ord("n"): "none"}


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--session", help="continue an existing session, e.g. S01 (default: start the next one)")
    p.add_argument("--person", default="julian")
    p.add_argument("--hand", choices=["left", "right", "both"])
    p.add_argument("--lighting", help="e.g. room, lamp-side, dim, daylight")
    p.add_argument("--notes", default="")
    p.add_argument("--burst", type=int, default=60, help="max images per burst")
    return p.parse_args()


def start_session(args, rig):
    known = {r["session"] for r in read_sessions()}
    if args.session:
        if args.session not in known:
            sys.exit(f"{args.session} is not in data/sessions.csv; omit --session to start a new one")
        return args.session
    if not args.hand or not args.lighting:
        sys.exit("A new session needs --hand and --lighting")
    session = next_session_id()
    add_session(session, args.person, args.hand, args.lighting, args.notes, rig["aspect"], rig["roi"])
    return session


def next_index(session, cls):
    files = class_files(session, cls)
    return int(files[-1].stem.rsplit("_", 1)[1]) + 1 if files else 0


def draw(view, stored, session, recording, burst, session_counts, total_counts):
    sh, sw = stored.shape
    inset = cv2.resize(stored, (2 * sw, 2 * sh), interpolation=cv2.INTER_NEAREST)
    view[10:10 + 2 * sh, 10:10 + 2 * sw] = cv2.cvtColor(inset, cv2.COLOR_GRAY2BGR)
    x0 = 2 * sw + 30
    cv2.putText(view, f"{session}   this session / all sessions", (x0, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    for i, c in enumerate(CLASSES):
        n = session_counts[c]
        color = (0, 200, 0) if n >= TARGET[c] else (0, 200, 255) if n > 0 else (0, 0, 255)
        cv2.putText(view, f"{c:>4}: {n:3d}/{TARGET[c]}   ({total_counts[c]})", (x0, 60 + 28 * i),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)
    if recording:
        cv2.circle(view, (40, 2 * sh + 50), 14, (0, 0, 255), -1)
        cv2.putText(view, f"REC  class {recording}   {len(burst)}", (65, 2 * sh + 60),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 255), 3)


def main():
    args = parse_args()
    rig = load_rig()
    cam = find_external(rig["name"])
    session = start_session(args, rig)
    cap = open_capture(cam)
    size = stored_size(rig["aspect"])
    print(f"Session {session}, camera [{cam.index}] {cam.name}, shape {rig['aspect']}, ROI {rig['roi']}")

    recording, burst, last_burst, last_save = None, [], [], 0.0
    session_counts, total_counts = counts([session]), counts()

    while True:
        ok, frame = cap.read()
        if not ok:
            print("Frame grab failed - was the webcam unplugged?")
            break
        now = time.monotonic()
        stored = to_stored(crop_roi(frame, rig["roi"]), size)

        if recording and now - last_save >= SAVE_EVERY_S:
            folder = RAW / session / recording
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{session}_{recording}_{next_index(session, recording):04d}.png"
            cv2.imwrite(str(path), stored)
            burst.append(path)
            session_counts[recording] += 1
            total_counts[recording] += 1
            last_save = now
            if len(burst) >= args.burst:
                print(f"  burst of {len(burst)} x '{recording}' (auto-stop)")
                recording, last_burst, burst = None, burst, []

        view = frame.copy()
        draw(view, stored, session, recording, burst, session_counts, total_counts)
        cv2.imshow("capture (external webcam)", view)

        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), 27):
            break
        if key in KEY_TO_CLASS and not recording:
            recording, burst, last_save = KEY_TO_CLASS[key], [], 0.0
        elif key == ord(" ") and recording:
            print(f"  burst of {len(burst)} x '{recording}'")
            recording, last_burst, burst = None, burst, []
        elif key == ord("u") and not recording and last_burst:
            for path in last_burst:
                path.unlink(missing_ok=True)
                cls = path.parent.name
                session_counts[cls] -= 1
                total_counts[cls] -= 1
            print(f"  undid {len(last_burst)} x '{last_burst[0].parent.name}'")
            last_burst = []

    cap.release()
    cv2.destroyAllWindows()
    print(f"{session} counts: {counts([session])}")


if __name__ == "__main__":
    main()
