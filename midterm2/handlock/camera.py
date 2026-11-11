"""Find and open the external USB webcam, never the MacBook's FaceTime camera or an iPhone (PLAN.md R8).

OpenCV knows cameras only by index, and macOS can reorder them. So the chosen index must pass three checks:
  1. its name, from AVFoundation (listed the way OpenCV's AVFoundation backend lists devices),
     is not FaceTime, and matches configs/camera.json once a camera has been saved there;
  2. resolution fingerprint: it delivers 1920x1080 (the M1 FaceTime camera tops out at 1280x720);
  3. no Continuity Camera (iPhone) is connected at all.

The physical rig (camera name + ROI box) lives in configs/camera.json, written by scripts/preview.py.
"""
import json
from dataclasses import dataclass
from pathlib import Path

import cv2

from handlock.preprocess import clamp_roi

ROOT = Path(__file__).resolve().parents[1]
CAMERA_JSON = ROOT / "configs" / "camera.json"

CAPTURE_W, CAPTURE_H = 1280, 720
PROBE_W, PROBE_H = 1920, 1080
DEFAULT_ASPECT, DEFAULT_ROI = "4:3", [160, 0, 960, 720]  # largest centered 4:3 box in 1280x720
PHONE_WORDS = ("iphone", "continuity")


class CameraError(RuntimeError):
    pass


@dataclass
class CameraInfo:
    index: int
    name: str
    max_size: tuple  # (w, h) it delivered when asked for 1920x1080


def mac_camera_names():
    """Camera names in the order OpenCV indexes them.

    OpenCV's AVFoundation backend sorts devices by uniqueID, not by AVFoundation's listing order.
    Assuming the listing order once picked the FaceTime camera as index 1 after a replug
    (RESULTS.md, rig 2); the 1080p fingerprint caught it.
    """
    import AVFoundation as AV

    types = [AV.AVCaptureDeviceTypeBuiltInWideAngleCamera, AV.AVCaptureDeviceTypeExternal]
    if hasattr(AV, "AVCaptureDeviceTypeContinuityCamera"):
        types.append(AV.AVCaptureDeviceTypeContinuityCamera)
    session = AV.AVCaptureDeviceDiscoverySession.discoverySessionWithDeviceTypes_mediaType_position_(
        types, AV.AVMediaTypeVideo, AV.AVCaptureDevicePositionUnspecified)
    devices = sorted(session.devices(), key=lambda d: str(d.uniqueID()))
    return [str(d.localizedName()) for d in devices]


def probe(index):
    """Ask camera `index` for 1920x1080 and return the frame size it actually delivers (None if it fails)."""
    cap = cv2.VideoCapture(index, cv2.CAP_AVFOUNDATION)
    try:
        if not cap.isOpened():
            return None
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, PROBE_W)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, PROBE_H)
        for _ in range(5):  # first frames can be empty while the camera wakes up
            ok, frame = cap.read()
            if ok:
                return frame.shape[1], frame.shape[0]
        return None
    finally:
        cap.release()


def load_rig():
    """{"name", "aspect", "roi"}. A camera.json without "aspect" predates D23 and was 16:9."""
    rig = {"name": None, "aspect": DEFAULT_ASPECT, "roi": DEFAULT_ROI}
    if CAMERA_JSON.exists():
        rig.update({"aspect": "16:9"} | json.loads(CAMERA_JSON.read_text()))
    rig["roi"] = clamp_roi(rig["roi"], CAPTURE_W, CAPTURE_H, rig["aspect"])
    return rig


def save_rig(name, aspect, roi):
    CAMERA_JSON.parent.mkdir(exist_ok=True)
    CAMERA_JSON.write_text(json.dumps({"name": name, "aspect": aspect, "roi": roi}, indent=2) + "\n")


def survey():
    """(names, [CameraInfo for every index]) - used by list_cameras.py and find_external().

    Cameras named FaceTime are never opened, not even to probe them (max_size None).
    """
    names = mac_camera_names()
    return names, [CameraInfo(i, n, None if "facetime" in n.lower() else probe(i)) for i, n in enumerate(names)]


def find_external(expected_name=None):
    """Return the CameraInfo of the external webcam, or raise CameraError explaining why not."""
    names, cams = survey()
    phones = [n for n in names if any(w in n.lower() for w in PHONE_WORDS)]
    if phones:
        raise CameraError(f"iPhone camera connected ({phones}). Turn off Continuity Camera on the phone "
                          "(Settings > General > AirPlay & Continuity) and try again.")
    ok = [c for c in cams
          if "facetime" not in c.name.lower()
          and c.max_size == (PROBE_W, PROBE_H)
          and (expected_name is None or c.name == expected_name)]
    if len(ok) == 1:
        return ok[0]
    table = "\n".join(f"  [{c.index}] {c.name}: {c.max_size}" for c in cams)
    if not ok:
        hint = f"expected name {expected_name!r}; " if expected_name else ""
        raise CameraError(f"External 1080p webcam not found ({hint}is it plugged in?). Cameras:\n{table}")
    raise CameraError(f"More than one camera could be the webcam; save the right one with preview.py:\n{table}")


def open_capture(cam: CameraInfo):
    """Open the verified camera at the capture resolution (1280x720)."""
    cap = cv2.VideoCapture(cam.index, cv2.CAP_AVFOUNDATION)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAPTURE_W)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAPTURE_H)
    for _ in range(10):
        ok, frame = cap.read()
        if ok:
            if (frame.shape[1], frame.shape[0]) != (CAPTURE_W, CAPTURE_H):
                raise CameraError(f"{cam.name} gave {frame.shape[1]}x{frame.shape[0]}, wanted {CAPTURE_W}x{CAPTURE_H}")
            return cap
    cap.release()
    raise CameraError(f"Could not read frames from [{cam.index}] {cam.name}")


# ---- Linux (the UNO Q) -------------------------------------------------------------------------------------
# No AVFoundation there: V4L2 lists every video device with a name in /sys/class/video4linux. The board's own
# video encoder/decoder (qcom-venus) show up too, and a webcam can expose a second, metadata-only node; the
# 1080p fingerprint check skips both.

def linux_cameras():
    """[(index, name)] for /dev/video*, in index order."""
    found = []
    for d in sorted(Path("/sys/class/video4linux").glob("video*"), key=lambda p: int(p.name[5:])):
        found.append((int(d.name[5:]), (d / "name").read_text().strip()))
    return found


def _open_v4l2(index, w, h):
    cap = cv2.VideoCapture(index, cv2.CAP_V4L2)
    # MJPG: the webcam compresses on board, so 1280x720 fits USB 2 at 30 fps (raw YUYV would drop to ~10 fps)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
    return cap


def find_external_linux():
    """The webcam's index on Linux: the only device that delivers 1920x1080. Raises CameraError otherwise."""
    tried = []
    for index, name in linux_cameras():
        if "venus" in name.lower():
            continue
        cap = _open_v4l2(index, PROBE_W, PROBE_H)
        size = None
        for _ in range(5):
            ok, frame = cap.read()
            if ok:
                size = (frame.shape[1], frame.shape[0])
                break
        cap.release()
        tried.append(f"  [{index}] {name}: {size}")
        if size == (PROBE_W, PROBE_H):
            return CameraInfo(index, name, size)
    raise CameraError("External 1080p webcam not found (is it plugged into the hub?). Devices:\n" + "\n".join(tried))


def open_capture_linux(cam: CameraInfo):
    """Open the webcam at the capture resolution, keeping only the newest frame (no backlog when we're slow)."""
    cap = _open_v4l2(cam.index, CAPTURE_W, CAPTURE_H)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    for _ in range(10):
        ok, frame = cap.read()
        if ok:
            if (frame.shape[1], frame.shape[0]) != (CAPTURE_W, CAPTURE_H):
                raise CameraError(f"{cam.name} gave {frame.shape[1]}x{frame.shape[0]}, wanted {CAPTURE_W}x{CAPTURE_H}")
            return cap
    cap.release()
    raise CameraError(f"Could not read frames from /dev/video{cam.index} ({cam.name})")
