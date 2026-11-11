"""Play the board's lock in GarageBand: board events over Wi-Fi -> MIDI notes on the Mac (Phase 7, D36).

Run from midterm2/ (the lock must be running on the UNO Q, on the same network):
  ../.venv/bin/python scripts/midi_bridge.py                     # board address from configs/midi.yaml
  ../.venv/bin/python scripts/midi_bridge.py --host 10.0.0.42
  ../.venv/bin/python scripts/midi_bridge.py --test    # no board: play digits 1-5 every 2 s, to check GarageBand

Then in GarageBand: open a project with a Software Instrument track selected. GarageBand plays MIDI from every
source, including "Finger Lock", which exists while this script runs. Every 5 s it measures the Wi-Fi round
trip to the board; at the end it prints the median one-way delay estimate.
"""
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from handlock.events import EventClient
from handlock.midi import MidiOut
from handlock.music import EventPlayer, load_music


def main():
    music = load_music()
    host = sys.argv[sys.argv.index("--host") + 1] if "--host" in sys.argv else music["board"]["host"]
    port = music["board"].get("port", 5005)
    out = MidiOut()
    player = EventPlayer(music, out)
    if "--test" in sys.argv:
        print('Playing digits 1-5 on "Finger Lock" every 2 s; you should hear them in GarageBand (Ctrl+C to stop)')
        try:
            while True:
                for d in "12345":
                    print(f"digit {d} -> notes {player({'type': 'digit', 'digit': d})}")
                    time.sleep(music.get("seconds", 0.6) + 0.1)
                time.sleep(2)
        except KeyboardInterrupt:
            out.all_off()
            return
    client = EventClient(host, port)
    rtts = []

    def pinger():
        while True:
            time.sleep(5)
            try:
                client.ping()
            except OSError:
                pass

    threading.Thread(target=pinger, daemon=True).start()
    print(f'MIDI source "Finger Lock" ready. Connecting to the lock at {host}:{port} (Ctrl+C to stop)')
    try:
        for event in client:
            kind = event["type"]
            if kind == "connected":
                print("connected to the lock")
            elif kind == "disconnected":
                print(f"not connected ({event['error']}); retrying...")
            elif kind == "pong":
                rtts.append(event["rtt_ms"])
            else:
                notes = player(event)
                delay = 1000 * (time.time() - event["t"])  # board and Mac clocks are NTP-synced, roughly
                print(f"{kind:7s} {event.get('digit') or event.get('result') or ''}"
                      + (f"  -> notes {notes}" if notes else "") + f"   (clock delay ~{delay:.0f} ms)")
    except KeyboardInterrupt:
        out.all_off()
        if rtts:
            print(f"Wi-Fi round trip over {len(rtts)} pings: median {np.median(rtts):.1f} ms "
                  f"(one way ~{np.median(rtts) / 2:.1f} ms), max {max(rtts):.1f} ms")


if __name__ == "__main__":
    main()
