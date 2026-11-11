"""A virtual MIDI source on macOS, straight from Apple's CoreMIDI through ctypes (DECISIONS.md D36).

No packages needed: python-rtmidi has no wheel for this Python (and building it needs a C++ compiler), and
pyobjc's CoreMIDI wrapper lacks MIDIReceived. Any app listening for MIDI (GarageBand, Logic, ...) sees a
source called "Finger Lock" for as long as the Python process runs.
"""
import ctypes as C
import threading

_cm = C.CDLL("/System/Library/Frameworks/CoreMIDI.framework/CoreMIDI")
_cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
_cf.CFStringCreateWithCString.restype = C.c_void_p
_cf.CFStringCreateWithCString.argtypes = [C.c_void_p, C.c_char_p, C.c_uint32]
UTF8 = 0x08000100


class _Packet(C.Structure):
    _pack_ = 4  # CoreMIDI declares its packet structs with #pragma pack(4)
    _fields_ = [("timeStamp", C.c_uint64), ("length", C.c_uint16), ("data", C.c_ubyte * 256)]


class _PacketList(C.Structure):
    _pack_ = 4
    _fields_ = [("numPackets", C.c_uint32), ("packet", _Packet)]


_cm.MIDIClientCreate.argtypes = [C.c_void_p, C.c_void_p, C.c_void_p, C.POINTER(C.c_uint32)]
_cm.MIDISourceCreate.argtypes = [C.c_uint32, C.c_void_p, C.POINTER(C.c_uint32)]
_cm.MIDIReceived.argtypes = [C.c_uint32, C.POINTER(_PacketList)]


def _cfstr(s):
    return _cf.CFStringCreateWithCString(None, s.encode(), UTF8)


class MidiOut:
    """midi.play([60, 64, 67], seconds=0.6) plays a C major chord on the virtual source."""

    def __init__(self, name="Finger Lock", channel=0):
        self.channel = channel
        self._client, self._source = C.c_uint32(), C.c_uint32()
        err = _cm.MIDIClientCreate(_cfstr("fingerlock"), None, None, C.byref(self._client)) \
            or _cm.MIDISourceCreate(self._client, _cfstr(name), C.byref(self._source))
        if err:
            raise RuntimeError(f"CoreMIDI error {err} creating the virtual source")
        self._lock = threading.Lock()

    def send(self, *data):
        """One MIDI message, e.g. send(0x90, 60, 100) = note on, middle C. Timestamp 0 means 'now'."""
        pl = _PacketList(1)
        pl.packet.length = len(data)
        pl.packet.data[:len(data)] = data
        with self._lock:
            _cm.MIDIReceived(self._source, C.byref(pl))

    def note_on(self, note, velocity=100):
        self.send(0x90 | self.channel, note, velocity)

    def note_off(self, note):
        self.send(0x80 | self.channel, note, 0)

    def play(self, notes, seconds=0.6, velocity=100):
        """Start the notes now and stop them `seconds` later, without blocking the caller."""
        for n in notes:
            self.note_on(n, velocity)
        timer = threading.Timer(seconds, lambda: [self.note_off(n) for n in notes])
        timer.daemon = True
        timer.start()

    def all_off(self):
        self.send(0xB0 | self.channel, 123, 0)  # "all notes off"
