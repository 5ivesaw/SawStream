import os
import uuid
import atexit
import json
import socket
import subprocess
import tempfile
import threading
import time
from concurrent.futures import Future
from pathlib import Path

from sawstream.storage import commit_partial_recording


PROPERTIES = {
    "time-pos": "pos",
    "metadata": "tags",
    "duration": "dur",
    "pause": "paused",
    "mute": "muted",
    "volume": "vol",
    "demuxer-cache-duration": "cache",
    "audio-bitrate": "bitrate",
    "audio-codec-name": "codec",
    "af-metadata/ss": "meter",
}


class HeadlessMPV:
    """Keep one IPC connection and cache the state mpv publishes on it."""

    def __init__(self, initial_volume: int = 100, *, silent_test=False):
        self._silent_test = silent_test
        self.initial_volume = initial_volume
        self._proc = None
        self._directory = None
        self._socket = None
        self._commands = threading.Lock()
        self._lifecycle = threading.RLock()
        self._state_lock = threading.Lock()
        self._pending = {}
        self._request = 0
        self._state = {}
        self._entry = None
        self._media = None
        self._seeked = False
        self._closed = False
        atexit.register(self.shutdown)

    def ensure_started(self) -> None:
        if self._closed:
            raise RuntimeError("Player is closed.")
        if self._proc and self._proc.poll() is None and self._socket:
            return
        self._close()
        self._directory = tempfile.TemporaryDirectory(prefix="sawstream-")
        path = str(Path(self._directory.name) / "mpv.sock")
        if os.name == "nt":
            path = r"\\.\pipe\sawstream-" + uuid.uuid4().hex
        try:
            self._proc = subprocess.Popen(
                [
                    "mpv.exe" if os.name == "nt" else "mpv", "--no-config", "--no-video", "--no-terminal", "--idle=yes",
                    "--audio-display=no", "--cache=yes", "--cache-secs=15", "--network-timeout=12",
                    "--demuxer-max-bytes=8MiB", "--demuxer-max-back-bytes=0",
                    "--ytdl=no", "--volume-max=150", f"--volume={self.initial_volume}",
                    f"--input-ipc-server={path}",
                    *(["--ao=null"] if self._silent_test else []),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            deadline = time.monotonic() + 5
            while True:
                try:
                    if os.name == "nt":
                        from sawstream.winpipe import NamedPipe
                        sock = NamedPipe(path)
                    else:
                        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        try:
                            sock.connect(path)
                        except OSError:
                            sock.close()
                            raise
                    break
                except OSError as exc:
                    if self._proc.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError(f"mpv IPC startup failed: {exc}") from exc
                    time.sleep(0.025)
            self._socket = sock
            threading.Thread(target=self._read, args=(sock,), daemon=True).start()
            # Read only this player's decoded signal. Unsupported filters are
            # optional and must never prevent loadfile or block IPC startup.
            self._command("af", "add", "@ss:lavfi=[astats=metadata=1:reset=1:"
                          "measure_perchannel=none:measure_overall=RMS_level]", wait=False)
            for index, prop in enumerate(PROPERTIES, 1):
                self._command("observe_property", index, prop, wait=False)
        except BaseException:
            self._close()
            raise

    def _read(self, sock: socket.socket) -> None:
        try:
            with sock.makefile("rb") as messages:
                for line in messages:
                    msg = json.loads(line)
                    with self._state_lock:
                        if self._socket is not sock:
                            break
                        pending = self._pending.pop(msg.get("request_id"), None)
                        if pending is not None:
                            pending.set_result(msg)
                        event = msg.get("event")
                        if event == "property-change" and msg["name"] in PROPERTIES:
                            key = PROPERTIES[msg["name"]]
                            self._state[key] = msg.get("data")
                            if key in ("pos", "paused") and self._state.get("pos") is not None:
                                self._state["pos_ts"] = time.monotonic()
                        elif event == "start-file":
                            self._entry = msg.get("playlist_entry_id")
                        elif event == "file-loaded" and self._state.get("phase") == "loading":
                            self._state["phase"] = "playing"
                            self._state["pos_ts"] = time.monotonic()
                            self._state["seek_seq"] = self._state.get("seek_seq", 0) + 1
                        elif event in {"seek", "playback-restart"}:
                            self._state["seek_seq"] = self._state.get("seek_seq", 0) + 1
                            self._state["pos_ts"] = time.monotonic()
                        elif event == "end-file" and msg.get("playlist_entry_id") == self._entry:
                            reason = msg.get("reason")
                            if reason in {"eof", "error"} and self._state.get("phase") != "stopped":
                                self._state["phase"] = reason
                                if reason == "error":
                                    self._state["error"] = msg.get("file_error") or "mpv could not play this track"
        except (OSError, ValueError):
            pass
        finally:
            with self._state_lock:
                if self._socket is sock:
                    self._socket = None
                    self._state["phase"] = "error"
                    self._state["error"] = "mpv disconnected"
                    for future in self._pending.values():
                        future.set_exception(RuntimeError("mpv disconnected"))
                    self._pending.clear()
            sock.close()

    def _command(self, *args, wait: bool = True):
        request = None
        try:
            with self._commands:
                with self._state_lock:
                    sock = self._socket
                    if sock is None:
                        if wait:
                            raise RuntimeError("mpv is unavailable")
                        return
                    self._request += 1
                    request = self._request
                    if wait:
                        future = self._pending[request] = Future()
                sock.sendall((json.dumps({"command": args, "request_id": request}) + "\n").encode())
            if wait:
                result = future.result(timeout=1.5)
                if result.get("error") != "success":
                    raise RuntimeError(f"mpv {args[0]}: {result.get('error')}")
                return result.get("data")
        except OSError:
            if wait:
                raise
        finally:
            if wait and request is not None:
                with self._state_lock:
                    self._pending.pop(request, None)

    def play_source(
        self, source: str, *, token: int, partial_path: str = "", final_path: str = "",
        headers: dict | None = None,
    ) -> bool:
        with self._lifecycle:
            self.ensure_started()
            saved = self.finalize_recording()
            self._command("set_property", "http-header-fields", [
                f"{key}: {value}" for key, value in (headers or {}).items()
                if "\r" not in str(value) and "\n" not in str(value)
            ])
            with self._state_lock:
                self._entry = None
                self._state.update(
                    token=token, phase="loading", meter=None, pos=0, pos_ts=time.monotonic(),
                    dur=0, tags=None, error=None, seek_seq=self._state.get("seek_seq", 0) + 1,
                )
                self._media = (partial_path, final_path) if partial_path else None
                self._seeked = False
            if self._media:
                self._command("set_property", "stream-record", partial_path)
            self._command("loadfile", source, "replace")
            self._command("set_property", "pause", False, wait=False)
            return saved

    def finalize_recording(self) -> bool:
        with self._lifecycle:
            with self._state_lock:
                media, self._media = self._media, None
                completed = self._state.get("phase") == "eof" and not self._seeked
            if not media:
                return False
            if self._socket:
                try:
                    self._command("set_property", "stream-record", "")
                except (OSError, RuntimeError, TimeoutError):
                    completed = False
            return commit_partial_recording(*media, completed=completed)

    def cancel_recording(self):
        with self._lifecycle:
            with self._state_lock:
                self._seeked = True
            self.finalize_recording()

    def toggle_pause(self) -> None:
        self._command("cycle", "pause", wait=False)

    def toggle_mute(self) -> None:
        self._command("cycle", "mute", wait=False)

    def seek(self, seconds: float) -> None:
        with self._state_lock:
            if self._state.get("phase") == "playing":
                self._seeked = True
        self._command("seek", seconds, "relative", wait=False)

    def seek_absolute(self, seconds: float) -> None:
        with self._state_lock:
            if self._state.get("phase") == "playing":
                self._seeked = True
        self._command("seek", max(0.0, float(seconds)), "absolute", wait=False)

    def adjust_volume(self, delta: int) -> int:
        self.initial_volume = max(0, min(150, self.initial_volume + delta))
        self._command("set_property", "volume", self.initial_volume, wait=False)
        return self.initial_volume

    def snapshot_state(self) -> dict:
        with self._state_lock:
            snap = self._state.copy()
        pos = snap.get("pos")
        pos_ts = snap.get("pos_ts")
        if (
            pos is not None
            and pos_ts is not None
            and snap.get("phase") == "playing"
            and not snap.get("paused")
        ):
            elapsed = max(0.0, time.monotonic() - pos_ts)
            if elapsed < 5.0:
                interp = float(pos) + elapsed
                dur = snap.get("dur")
                if dur and dur > 0:
                    interp = min(interp, float(dur))
                snap["pos"] = interp
        return snap

    def live_position_us(self) -> int:
        """Exact interpolated mpv playback position in microseconds right now."""
        with self._state_lock:
            pos = self._state.get("pos")
            pos_ts = self._state.get("pos_ts")
            phase = self._state.get("phase")
            paused = self._state.get("paused")
            dur = self._state.get("dur")
        if pos is None:
            return 0
        val = float(pos)
        if pos_ts is not None and phase == "playing" and not paused:
            elapsed = max(0.0, time.monotonic() - pos_ts)
            if elapsed < 5.0:
                val += elapsed
                if dur and dur > 0:
                    val = min(val, float(dur))
        return max(0, int(round(val * 1_000_000)))

    def stop(self) -> None:
        with self._state_lock:
            if self._state.get("phase") in {"loading", "playing"}:
                self._state["phase"] = "stopped"
        self._command("stop", wait=False)

    def _close(self) -> None:
        if self._socket:
            try:
                self._socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait()
        self._proc = None
        with self._state_lock:
            self._socket = None
            for future in self._pending.values():
                future.set_exception(RuntimeError("mpv closed"))
            self._pending.clear()
            self._state.clear()
        if self._directory:
            self._directory.cleanup()
            self._directory = None

    def shutdown(self) -> None:
        with self._lifecycle:
            self._closed = True
            self.finalize_recording()
            self._close()
        atexit.unregister(self.shutdown)
