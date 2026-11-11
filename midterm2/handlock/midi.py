"""A virtual MIDI source on macOS, straight from Apple's CoreMIDI through ctypes (DECISIONS.md D36).

No packages needed: python-rtmidi has no wheel for this Python (and building it needs a C++ compiler), and
pyobjc's CoreMIDI wrapper lacks MIDIReceived. Two ways out:
  MidiOut()             a virtual source "Finger Lock" that exists while the script runs. GarageBand seems to pick
                        sources up only when it starts, so start the script first, then GarageBand.
  MidiOut(iac=True)     the Mac's built-in IAC bus, which always exists once switched on (Audio MIDI Setup), so
                        GarageBand finds it whatever the order (RESULTS.md, Phase 7).
"""
import ctypes as C
import threading
import time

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
_cm.MIDIOutputPortCreate.argtypes = [C.c_uint32, C.c_void_p, C.POINTER(C.c_uint32)]
_cm.MIDISend.argtypes = [C.c_uint32, C.c_uint32, C.POINTER(_PacketList)]
_cm.MIDIObjectSetIntegerProperty.argtypes = [C.c_uint32, C.c_void_p, C.c_int32]
_cm.MIDIObjectGetStringProperty.argtypes = [C.c_uint32, C.c_void_p, C.POINTER(C.c_void_p)]
_cm.MIDIGetNumberOfDestinations.restype = C.c_ulong
_cm.MIDIGetDestination.restype = C.c_uint32
_cm.MIDIGetDestination.argtypes = [C.c_ulong]
_cf.CFStringGetCString.argtypes = [C.c_void_p, C.c_char_p, C.c_long, C.c_uint32]
STABLE_ID = 0x464C4B31  # "FLK1": the same ID every run, so apps can recognise the source as the same device


_cf.CFRunLoopRunInMode.restype = C.c_int32
_cf.CFRunLoopRunInMode.argtypes = [C.c_void_p, C.c_double, C.c_bool]
_DEFAULT_MODE = C.c_void_p.in_dll(_cf, "kCFRunLoopDefaultMode")


def pump(seconds):
    """Run this thread's macOS event loop for `seconds` (call from the main thread, where MidiOut was made).

    GarageBand played our notes from lock_app.py, where cv2.waitKey runs this loop, but not from a windowless
    script that never ran it; so the bridge runs it too. Falls back to sleeping if the loop has nothing to run.
    """
    if _cf.CFRunLoopRunInMode(_DEFAULT_MODE, seconds, False) == 1:  # kCFRunLoopRunFinished: nothing to run
        time.sleep(seconds)


def _cfstr(s):
    return _cf.CFStringCreateWithCString(None, s.encode(), UTF8)


def _name(obj):
    out, buf = C.c_void_p(), C.create_string_buffer(256)
    _cm.MIDIObjectGetStringProperty(obj, C.c_void_p.in_dll(_cm, "kMIDIPropertyName"), C.byref(out))
    if out.value:
        _cf.CFStringGetCString(out, buf, 256, UTF8)
    return buf.value.decode()


def iac_destination():
    """The first IAC bus ("IAC Driver Bus 1", or just "Bus 1"), or None if the IAC Driver is switched off."""
    for i in range(_cm.MIDIGetNumberOfDestinations()):
        d = _cm.MIDIGetDestination(i)
        if "bus" in _name(d).lower():
            return d
    return None


class MidiOut:
    """midi.play([60, 64, 67], seconds=0.6) plays a C major chord on the virtual source."""

    def __init__(self, name="Finger Lock", channel=0, iac=False):
        self.channel = channel
        self._client, self._source, self._port = C.c_uint32(), C.c_uint32(), C.c_uint32()
        self._lock = threading.Lock()
        if _cm.MIDIClientCreate(_cfstr("fingerlock"), None, None, C.byref(self._client)):
            raise RuntimeError("CoreMIDI: could not create a client")
        if iac:
            self._dest = iac_destination()
            if self._dest is None:
                raise RuntimeError("The IAC Driver is off. Open Audio MIDI Setup > Window > Show MIDI Studio, "
                                   "double-click IAC Driver, tick 'Device is online'.")
            _cm.MIDIOutputPortCreate(self._client, _cfstr("out"), C.byref(self._port))
            self.name = _name(self._dest)
        else:
            self._dest = None
            if _cm.MIDISourceCreate(self._client, _cfstr(name), C.byref(self._source)):
                raise RuntimeError("CoreMIDI: could not create the virtual source")
            _cm.MIDIObjectSetIntegerProperty(self._source, C.c_void_p.in_dll(_cm, "kMIDIPropertyUniqueID"), STABLE_ID)
            self.name = name

    def send(self, *data):
        """One MIDI message, e.g. send(0x90, 60, 100) = note on, middle C. Timestamp 0 means 'now'."""
        pl = _PacketList(1)
        pl.packet.length = len(data)
        pl.packet.data[:len(data)] = data
        with self._lock:
            if self._dest is not None:
                _cm.MIDISend(self._port, self._dest, C.byref(pl))  # into the IAC bus, out to GarageBand
            else:
                _cm.MIDIReceived(self._source, C.byref(pl))  # "this source just produced these bytes"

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
