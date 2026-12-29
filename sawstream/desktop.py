"""Publish SawStream playback to desktop media controls over MPRIS."""

import asyncio
import hashlib
import os
import subprocess
import time
import urllib.request
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from dbus_next import Variant
from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, dbus_property, method, signal
from dbus_next.constants import PropertyAccess

from sawstream.storage import THUMB_CACHE


class DesktopRoot(ServiceInterface):
    def __init__(self):
        super().__init__("org.mpris.MediaPlayer2")

    @dbus_property(access=PropertyAccess.READ)
    def Identity(self) -> 's':
        return "SawStream"

    @dbus_property(access=PropertyAccess.READ)
    def DesktopEntry(self) -> 's':
        return "sawstream"

    @dbus_property(access=PropertyAccess.READ)
    def CanRaise(self) -> 'b':
        return False

    @dbus_property(access=PropertyAccess.READ)
    def CanQuit(self) -> 'b':
        return False

    @dbus_property(access=PropertyAccess.READ)
    def HasTrackList(self) -> 'b':
        return False

    @dbus_property(access=PropertyAccess.READ)
    def SupportedUriSchemes(self) -> 'as':
        return []

    @dbus_property(access=PropertyAccess.READ)
    def SupportedMimeTypes(self) -> 'as':
        return []


class DesktopPlayer(ServiceInterface):
    def __init__(self, controls):
        super().__init__("org.mpris.MediaPlayer2.Player")
        self.controls = controls
        self.bus = None
        self.values = {"PlaybackStatus": "Stopped", "Metadata": {}, "CanGoNext": False, "CanGoPrevious": False}
        self.position = 0
        self._position_ts = time.monotonic()
        self._last_seek_seq = -1
        self._last_expected_pos = 0
        self.volume = 1.0

    async def connect(self):
        bus = None
        try:
            bus = await MessageBus().connect()
            bus.export("/org/mpris/MediaPlayer2", DesktopRoot())
            bus.export("/org/mpris/MediaPlayer2", self)
            self.bus_name = f"org.mpris.MediaPlayer2.sawstream.instance{os.getpid()}"
            await bus.request_name(self.bus_name)
            self.bus = bus
        except asyncio.CancelledError:
            if bus:
                bus.disconnect()
            raise
        except Exception:
            if bus:
                bus.disconnect()

    async def disconnect(self):
        # A Stop request can end Lite immediately. Release the name after
        # pending method replies have reached the bus, then close the socket.
        if self.bus:
            try:
                await asyncio.wait_for(self.bus.release_name(self.bus_name), timeout=.5)
            except Exception:
                pass
            finally:
                self.close()

    def close(self):
        if self.bus:
            self.bus.disconnect()
            self.bus = None

    def publish(self, track=None, state=None, *, next_track=False, previous=False):
        state = state or {}
        now = time.monotonic()
        status = "Stopped"
        metadata = {}
        new_pos_us = int((state.get("pos") or 0) * 1_000_000)
        prev_status = self.values["PlaybackStatus"]
        expected_us = self._current_position_us(now)
        self.position = new_pos_us
        self._position_ts = now
        if state.get("vol") is not None:
            self.volume = float(state["vol"]) / 100
        if track and state.get("phase") == "playing":
            status = "Paused" if state.get("paused") else "Playing"
            tags = {key.lower(): value for key, value in (state.get("tags") or {}).items()}
            title = tags.get("title") or track["title"]
            artist = tags.get("artist") or track.get("author")
            album = tags.get("album") or track.get("album")
            metadata = {
                "mpris:trackid": Variant("o", f"/io/sawstream/Track/{state.get('token', 0)}"),
                "xesam:title": Variant("s", title),
            }
            if artist and artist not in ("YouTube", "Unknown", "Offline Library", "Offline (Music)", "Local File"):
                metadata["xesam:artist"] = Variant("as", [artist])
            if album:
                metadata["xesam:album"] = Variant("s", album)
            if url := track.get("webpage_url"):
                metadata["xesam:url"] = Variant("s", str(url))
            if duration := state.get("dur") or track.get("duration"):
                metadata["mpris:length"] = Variant("x", int(duration * 1_000_000))
            key = (state.get("token"), track.get("art_path"))
            if getattr(self, "_art_key", None) != key:
                self._art_key = key
                self._art = cover_uri(track)
            art = self._art
            if art:
                metadata["mpris:artUrl"] = Variant("s", art)
            if lyrics_file := track.get("lyrics_file"):
                metadata["sawstream:lyricsFile"] = Variant("s", str(lyrics_file))
                metadata["sawstream:lyricsSource"] = Variant("s", str(track.get("lyrics_source") or ""))
                metadata["sawstream:lyricsSynced"] = Variant("b", bool(track.get("lyrics_synced")))
                metadata["sawstream:lyricsWordSynced"] = Variant("b", bool(track.get("lyrics_word_synced")))
                metadata["sawstream:lyricsRev"] = Variant("x", int(track.get("lyrics_rev") or 1))
        changed = {"PlaybackStatus": status, "Metadata": metadata,
                   "CanGoNext": next_track, "CanGoPrevious": previous}
        changed = {key: value for key, value in changed.items() if self.values[key] != value}
        if changed:
            self.values.update(changed)
            if self.bus:
                self.emit_properties_changed(changed)
        seek_seq = state.get("seek_seq", 0)
        jumped = (
            status == "Playing"
            and prev_status == "Playing"
            and not changed
            and abs(new_pos_us - expected_us) > 650_000
        )
        unpaused = status == "Playing" and prev_status == "Paused"
        if self.bus and status in ("Playing", "Paused") and (seek_seq != self._last_seek_seq or jumped or unpaused):
            self._last_seek_seq = seek_seq
            self.Seeked(self._current_position_us(now))
        elif seek_seq != self._last_seek_seq:
            self._last_seek_seq = seek_seq

    def _current_position_us(self, now: float | None = None) -> int:
        if pos_fn := self.controls.get("position"):
            try:
                return int(pos_fn())
            except Exception:
                pass
        if self.values["PlaybackStatus"] != "Playing":
            return self.position
        elapsed = max(0.0, (time.monotonic() if now is None else now) - self._position_ts)
        if elapsed > 10.0:
            return self.position
        return self.position + int(elapsed * 1_000_000)

    @signal()
    def Seeked(self, Position: 'x') -> 'x':
        return Position

    @dbus_property(access=PropertyAccess.READ)
    def PlaybackStatus(self) -> 's':
        return self.values["PlaybackStatus"]

    @dbus_property(access=PropertyAccess.READ)
    def Metadata(self) -> 'a{sv}':
        return self.values["Metadata"]

    @dbus_property(access=PropertyAccess.READ)
    def CanGoNext(self) -> 'b':
        return self.values["CanGoNext"]

    @dbus_property(access=PropertyAccess.READ)
    def CanGoPrevious(self) -> 'b':
        return self.values["CanGoPrevious"]

    @dbus_property(access=PropertyAccess.READ)
    def Position(self) -> 'x':
        return self._current_position_us()

    @dbus_property(access=PropertyAccess.READ)
    def Rate(self) -> 'd':
        return 1.0

    @dbus_property(access=PropertyAccess.READ)
    def MinimumRate(self) -> 'd':
        return 1.0

    @dbus_property(access=PropertyAccess.READ)
    def MaximumRate(self) -> 'd':
        return 1.0

    @dbus_property(access=PropertyAccess.READWRITE)
    def Volume(self) -> 'd':
        return self.volume

    @Volume.setter
    def Volume(self, value: 'd'):
        clamped = max(0.0, min(1.5, float(value)))
        self.volume = clamped
        if handler := self.controls.get("volume"):
            handler(int(round(clamped * 100)))

    @dbus_property(access=PropertyAccess.READ)
    def CanControl(self) -> 'b':
        return True

    @dbus_property(access=PropertyAccess.READ)
    def CanPlay(self) -> 'b':
        return True

    @dbus_property(access=PropertyAccess.READ)
    def CanPause(self) -> 'b':
        return True

    @dbus_property(access=PropertyAccess.READ)
    def CanSeek(self) -> 'b':
        return bool(self.controls.get("seek") or self.controls.get("set_position"))

    @method()
    def Seek(self, Offset: 'x'):
        if handler := self.controls.get("seek"):
            handler(float(Offset) / 1_000_000.0)

    @method()
    def SetPosition(self, TrackId: 'o', Position: 'x'):
        current_id = self.values["Metadata"].get("mpris:trackid")
        if current_id is not None and current_id.value != TrackId:
            return
        if handler := self.controls.get("set_position"):
            handler(max(0.0, float(Position) / 1_000_000.0))

    @method()
    def AdjustLyricsOffset(self, DeltaMs: 'x') -> 'x':
        if handler := self.controls.get("nudge_lyrics"):
            res = handler(int(DeltaMs))
            return int(res) if res is not None else 0
        return 0

    @method()
    def PlayPause(self):
        self.controls["pause"]()

    @method()
    def Play(self):
        if self.PlaybackStatus != "Playing":
            self.PlayPause()

    @method()
    def Pause(self):
        if self.PlaybackStatus == "Playing":
            self.PlayPause()

    @method()
    def Next(self):
        if self.CanGoNext:
            self.controls["next"]()

    @method()
    def Previous(self):
        if self.CanGoPrevious:
            self.controls["previous"]()

    @method()
    def Stop(self):
        self.controls["stop"]()


def _is_standard_image(path: Path) -> bool:
    try:
        with path.open("rb") as image:
            head = image.read(8)
        return head.startswith(b"\xff\xd8") or head.startswith(b"\x89PNG\r\n\x1a\n")
    except OSError:
        return False


def _to_square_jpeg(data: bytes, dest: Path) -> str:
    try:
        proc = subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", "pipe:0",
             "-frames:v", "1", "-vf", "crop=min(iw\\,ih):min(iw\\,ih),scale=300:300",
             "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "3", "pipe:1"],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4,
        )
        out = proc.stdout if proc.returncode == 0 and proc.stdout else None
        if not out and (data.startswith(b"\xff\xd8") or data.startswith(b"\x89PNG\r\n\x1a\n")):
            out = data
        if not out:
            return ""
        THUMB_CACHE.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=THUMB_CACHE, delete=False) as file:
            tmp = Path(file.name)
            try:
                file.write(out)
                file.close()
                tmp.replace(dest)
            finally:
                tmp.unlink(missing_ok=True)
        return str(dest)
    except (OSError, subprocess.TimeoutExpired):
        return ""


def cover_uri(track: dict) -> str:
    if track.get("art_path"):
        p = Path(track["art_path"]).absolute()
        if p.is_file() and _is_standard_image(p):
            return p.as_uri()
    for video_id in (track.get("offline_id"), track.get("id")):
        if video_id and video_id.isascii() and video_id.replace("-", "").replace("_", "").isalnum():
            cached = THUMB_CACHE / f"{video_id}.jpg"
            if cached.is_file() and _is_standard_image(cached):
                return cached.as_uri()
    link = track.get("thumbnail") or ""
    if not track.get("local_path") and urlsplit(link).scheme in ("http", "https"):
        return link
    return ""


def local_cover(track: dict) -> str:
    known = cover_uri(track)
    if known.startswith("file:"):
        return ""
    source = Path(track["local_path"])
    for path in (source.with_suffix(".jpg"), source.with_suffix(".png"), source.parent / "cover.jpg",
                 source.parent / "cover.png", source.parent / "folder.jpg"):
        if path.is_file():
            return str(path)
    if source.suffix.lower() not in (".mp3", ".m4a", ".flac", ".ogg"):
        return ""
    try:
        stamp = source.stat().st_mtime_ns
        key = hashlib.sha256(f"{source}:{stamp}".encode()).hexdigest()
        dest = THUMB_CACHE / f"embedded-{key}.jpg"
        if dest.is_file():
            return str(dest)
        image = subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(source), "-map", "0:v:0",
             "-frames:v", "1", "-vf", "scale=480:480:force_original_aspect_ratio=decrease",
             "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4,
        )
        if image.returncode == 0 and image.stdout:
            THUMB_CACHE.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=THUMB_CACHE, delete=False) as file:
                tmp = Path(file.name)
                try:
                    file.write(image.stdout)
                    file.close()
                    tmp.replace(dest)
                finally:
                    tmp.unlink(missing_ok=True)
            return str(dest)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def prepare_cover(track: dict) -> str:
    for video_id in (track.get("offline_id"), track.get("id")):
        if video_id and video_id.isascii() and video_id.replace("-", "").replace("_", "").isalnum():
            cached = THUMB_CACHE / f"{video_id}.jpg"
            if cached.is_file():
                if _is_standard_image(cached):
                    return str(cached)
                try:
                    return _to_square_jpeg(cached.read_bytes(), cached)
                except OSError:
                    pass
    if track.get("local_path"):
        if embedded := local_cover(track):
            return embedded
    url = cover_uri(track)
    if not url.startswith(("https://", "http://")):
        link = track.get("thumbnail") or ""
        if urlsplit(link).scheme in ("http", "https"):
            url = link
    if not url or "i.ytimg.com" in url:
        from sawstream.music import music_cover_url
        ytm_url = music_cover_url(
            track.get("offline_id") or track.get("id") or "",
            track.get("title") or "",
            track.get("author") or "",
        )
        if ytm_url:
            url = ytm_url
    if url.startswith(("https://", "http://")):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "SawStream/2.5"})
            with urllib.request.urlopen(request, timeout=3) as response:
                if response.headers.get_content_maintype() != "image":
                    return ""
                image = response.read(2 * 1024 * 1024 + 1)
            if not image or len(image) > 2 * 1024 * 1024:
                return ""
            video_id = track.get("offline_id") or track.get("id")
            if video_id and video_id.isascii() and video_id.replace("-", "").replace("_", "").isalnum():
                dest = THUMB_CACHE / f"{video_id}.jpg"
            else:
                identity = hashlib.sha256(url.encode()).hexdigest()
                dest = THUMB_CACHE / f"cover-{identity}.jpg"
            return _to_square_jpeg(image, dest)
        except (OSError, ValueError):
            pass
    return ""
