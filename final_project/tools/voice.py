"""Push-to-talk speech-to-text for tools/chat.py, offline on this laptop (faster-whisper).

    ../.venv/bin/python tools/voice.py              # test it alone: Enter to start, Enter to stop
    ../.venv/bin/python tools/voice.py --list       # list microphones (MacBook mic is the default)
    ../.venv/bin/python tools/voice.py --mic AirPods  # use another one, by name or number

Nothing leaves the laptop except the final text, which chat.py publishes like a typed command.
The model downloads once (~150 MB for base.en) into the Hugging Face cache.
"""

import re
import sys
import threading
import time

import numpy as np

RATE = 16000                                    # what Whisper expects
MODEL = "base.en"                               # "small.en" is more accurate but ~3x slower
MAX_SECONDS = 15                                # a command is a sentence or two

# Words the commands use. Whisper is biased toward them, so "sit" is less often heard as "set".
VOCAB = ("Robot commands: stand up, sit down, stand, sit, walk forward, walk backward, steps, "
         "wave, wait, seconds, reply, matrix, stop, resume, dance.")


NUMBERS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty".split())}
NUMBER_WORD = re.compile(r"\b(" + "|".join(NUMBERS) + r")\b", re.I)


def tidy(text):
    """'Wait three seconds.' -> 'Wait 3 seconds': digits are what the board's planners expect."""
    text = NUMBER_WORD.sub(lambda m: NUMBERS[m.group(1).lower()], text)
    return text.rstrip(" .")


PREFERRED = ("macbook", "built-in")              # the laptop's own mic, not AirPods/Bluetooth


def refresh():
    """Re-scan audio devices. PortAudio keeps the list from when it started, so a mic that came
    or went since (AirPods connecting, Bluetooth turned off) is otherwise wrong or missing."""
    import sounddevice as sd
    try:
        sd._terminate()
        sd._initialize()
    except Exception:                           # noqa: BLE001 - keep the old list rather than fail
        pass


def mics():
    """[(index, name)] of input devices, freshly scanned."""
    import sounddevice as sd
    refresh()
    return [(i, d["name"]) for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]


def pick_mic(want=None):
    """Device index for `want`: a name (or part of one), an index, or None = the MacBook's own
    microphone if there is one, else the system default."""
    found = mics()
    if isinstance(want, int) or (isinstance(want, str) and want.isdigit()):
        return int(want)
    if want:
        for i, name in found:
            if want.lower() in name.lower():
                return i
        raise RuntimeError(f"no microphone named {want!r} (have: {', '.join(n for _, n in found)})")
    for i, name in found:
        if any(p in name.lower() for p in PREFERRED):
            return i
    if not found:
        raise RuntimeError("no microphone found")
    return None                                 # system default


def list_mics():
    default = pick_mic()
    for i, name in mics():
        print(f"{i:3d}  {name}{'   <- used by default' if i == default else ''}")


class Voice:
    def __init__(self, model=MODEL, mic=None):
        self.model_name, self.mic = model, mic
        self.model = None
        self.error = None
        self.ready = threading.Event()
        self._chunks, self._stream, self._rate = [], None, None

    def load_async(self):
        """Load the model in the background (a few seconds; the first time also downloads it)."""
        def load():
            try:
                from faster_whisper import WhisperModel
                self.model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
            except Exception as e:              # noqa: BLE001 - reported to the user by chat.py
                self.error = e
            self.ready.set()
        threading.Thread(target=load, daemon=True).start()

    @property
    def recording(self):
        return self._stream is not None

    def start(self):
        import sounddevice as sd
        mic = pick_mic(self.mic)                # re-scanned every time, so it follows Bluetooth changes
        dev = sd.query_devices(mic, kind="input")
        self._rate = int(dev["default_samplerate"])     # record at the mic's own rate, resample later
        self._chunks = []
        self._stream = sd.InputStream(device=mic, channels=1, samplerate=self._rate,
                                      dtype="float32", callback=self._on_audio)
        self._stream.start()
        return dev["name"]

    def _on_audio(self, data, frames, t, status):
        if sum(len(c) for c in self._chunks) < MAX_SECONDS * self._rate:
            self._chunks.append(data[:, 0].copy())

    def stop(self):
        """Stop recording -> (text, seconds of audio, seconds to transcribe)."""
        self._stream.stop()
        self._stream.close()
        self._stream = None
        audio = np.concatenate(self._chunks) if self._chunks else np.zeros(0, np.float32)
        secs = len(audio) / self._rate
        if secs < 0.3:
            return "", secs, 0.0
        if not np.any(audio):                   # exact zeros: macOS hands out silence when access is denied
            raise RuntimeError("the microphone recorded pure silence: macOS is probably blocking it. "
                               "System Settings > Privacy & Security > Microphone: allow your terminal "
                               "(or VS Code), then restart it")
        if self._rate != RATE:                  # linear resample to 16 kHz (fine for speech)
            n = int(len(audio) * RATE / self._rate)
            audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)
        self.ready.wait()
        if self.error:
            raise RuntimeError(f"speech model failed to load: {self.error}")
        t0 = time.perf_counter()
        segments, _ = self.model.transcribe(audio, language="en", beam_size=5, initial_prompt=VOCAB,
                                            vad_filter=True, condition_on_previous_text=False)
        text = tidy(" ".join(s.text.strip() for s in segments).strip())
        return text, secs, time.perf_counter() - t0


def main():
    if "--list" in sys.argv:
        return list_mics()
    mic = sys.argv[sys.argv.index("--mic") + 1] if "--mic" in sys.argv else None
    v = Voice(mic=mic)
    v.load_async()
    print("loading the speech model...")
    v.ready.wait()
    if v.error:
        sys.exit(f"could not load the model: {v.error}")
    while True:
        try:
            input("Enter to talk (Ctrl+C to quit) ")
            print(f"  listening on {v.start()}... Enter to stop")
            input()
        except (KeyboardInterrupt, EOFError):
            break
        text, secs, took = v.stop()
        print(f"  heard ({secs:.1f} s audio, {took:.1f} s to transcribe): {text!r}")


if __name__ == "__main__":
    main()
