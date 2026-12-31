"""Offline installation check using the same player and IPC as the Deck."""
import os
from pathlib import Path
import tempfile
import time
import wave

from sawstream.engine import HeadlessMPV
from sawstream.scene import SOURCE, _frames, _braille


def main():
    if os.name == "nt":
        from sawstream.wintools import configure
        configure()
    frames = _frames(SOURCE)
    _braille(next(frames)[0], 32, 6)
    frames.close()
    with tempfile.TemporaryDirectory(prefix="sawstream check ") as folder:
        path = Path(folder, "silent test.wav")
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, 44100, 0, "NONE", ""))
            wav.writeframes(bytes(88200))
        player = HeadlessMPV(silent_test=True)
        try:
            player.play_source(str(path), token=1)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                state = player.snapshot_state()
                if state.get("phase") == "error":
                    raise RuntimeError(state.get("error") or "mpv loading failed")
                if state.get("phase") == "eof" or (state.get("pos") or 0) > .15:
                    print("Passed: Unicode renderer, mpv IPC and silent local playback")
                    return
                time.sleep(.05)
            raise TimeoutError("mpv connected but local playback did not advance")
        finally:
            player.shutdown()


if __name__ == "__main__":
    main()
