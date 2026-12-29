import json
import os
import re
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "sawstream"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "sawstream"
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
THUMB_CACHE = CACHE_DIR / "thumbs"
LYRICS_CACHE = CACHE_DIR / "lyrics"

MUSIC_DIR = Path.home() / "Music"
VIDEO_DIR = Path.home() / "Downloads"
ANIME_DIR = Path.home() / "Videos" / "Anime"
MOVIE_DIR = Path.home() / "Videos" / "Movies"

SETTINGS_FILE = CONFIG_DIR / "settings.json"
FAVORITES_FILE = CONFIG_DIR / "favorites.json"
HISTORY_FILE = CONFIG_DIR / "history.json"
RADIO_PLAYLISTS_FILE = CONFIG_DIR / "radio_playlists.json"

AUDIO_EXTS = (".mka", ".mp3", ".m4a", ".opus", ".webm", ".ogg", ".flac", ".wav")
VIDEO_EXTS = (".mkv", ".mp4", ".webm", ".mov", ".avi")
ALL_MEDIA_EXTS = AUDIO_EXTS + VIDEO_EXTS

DEFAULT_SETTINGS = {
    "auto_save_music": True,
    "auto_save_video": False,
    "auto_save_anime": False,
    "auto_save_movies": False,
    "volume": 100,
    "repeat_mode": "OFF",
    "vis_style": "SPEAK",
    "vis_theme": "CRIMSON",
}


def ensure_dirs() -> None:
    for d in (CONFIG_DIR, CACHE_DIR, THUMB_CACHE, LYRICS_CACHE, MUSIC_DIR, VIDEO_DIR, ANIME_DIR, MOVIE_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_json(path: Path, default):
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default.copy() if isinstance(default, (dict, list)) else default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            json.dump(data, file, indent=2, ensure_ascii=False)
            file.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def load_settings() -> dict:
    cfg = DEFAULT_SETTINGS.copy()
    saved = load_json(SETTINGS_FILE, {})
    if isinstance(saved, dict):
        cfg.update(saved)
    try:
        cfg["volume"] = max(0, min(150, int(cfg["volume"])))
    except (ValueError, TypeError, OverflowError):
        cfg["volume"] = DEFAULT_SETTINGS["volume"]
    if cfg["repeat_mode"] not in ("OFF", "ALL", "ONE"):
        cfg["repeat_mode"] = "OFF"
    return cfg


def save_settings(cfg: dict) -> None:
    save_json(SETTINGS_FILE, cfg)


def load_radio_playlists() -> list[dict]:
    data = load_json(RADIO_PLAYLISTS_FILE, [])
    return [item for item in data if isinstance(item, dict) and item.get("url")] if isinstance(data, list) else []


def save_radio_playlists(items: list[dict]) -> None:
    save_json(RADIO_PLAYLISTS_FILE, items)


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|\r\n\t]+', " ", name or "").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = cleaned.strip(" .")
    if re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", cleaned, re.I):
        cleaned = "_" + cleaned
    return cleaned[:92].encode()[:180].decode(errors="ignore") or "media"


def extract_vid_id(url: str) -> str:
    try:
        parsed = urlsplit(normalize_url(url))
        host = parsed.hostname
        path = parsed.path.strip("/").split("/")
        if host == "youtu.be":
            candidate = path[0]
        elif host == "youtube.com" or (host or "").endswith(".youtube.com"):
            candidate = path[1] if len(path) > 1 and path[0] in {"shorts", "embed", "live"} else (
                parse_qs(parsed.query).get("v", [""])[0]
            )
        else:
            return ""
    except ValueError:
        return ""
    return candidate if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate) else ""


def is_url(text: str) -> bool:
    s = (text or "").strip().lower()
    return s.startswith(("http://", "https://", "www.", "youtube.com/", "youtu.be/", "music.youtube.com/", "open.spotify.com/"))


def normalize_url(text: str) -> str:
    s = (text or "").strip()
    if s and not s.lower().startswith(("http://", "https://")):
        return "https://" + s
    return s


def fmt_dur(sec) -> str:
    try:
        s = int(float(sec))
        if s <= 0:
            return "0:00"
        m, s = divmod(s, 60)
        h, m = divmod(m, 60)
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
    except Exception:
        return "0:00"


def fmt_size(num_bytes: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num_bytes < 1024:
            return f"{num_bytes:.1f} {unit}" if unit != "B" else f"{num_bytes} B"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} TB"


TAGGED_VIDEO = re.compile(r"\[([A-Za-z0-9_-]{11})\]")


def _local_media(directory: Path, extensions: tuple[str, ...]):
    try:
        for path in directory.iterdir():
            if path.name.startswith(".sawstream-") or path.suffix.lower() not in extensions:
                continue
            try:
                info = path.stat()
                if stat.S_ISREG(info.st_mode) and info.st_size > 0:
                    yield path, info
            except OSError:
                continue
    except OSError:
        return


def offline_file_index(directory: Path, extensions: tuple[str, ...] = ALL_MEDIA_EXTS) -> dict[str, str]:
    files = {}
    for path, _ in _local_media(directory, extensions):
        tag = TAGGED_VIDEO.search(path.name)
        if tag:
            files.setdefault(tag.group(1), str(path))
    return files


def find_offline_file(directory: Path, vid_id: str = "", exact_title: str = "", *,
                      extensions: tuple[str, ...] = ALL_MEDIA_EXTS) -> str | None:
    """Match a saved video ID or an exact sanitized title."""
    if vid_id:
        token = f"[{vid_id}]"
        return next((str(path) for path, _ in _local_media(directory, extensions) if token in path.name), None)
    target = sanitize_filename(exact_title).lower() if exact_title else ""
    if len(target) >= 4:
        for path, _ in _local_media(directory, extensions):
            stem = re.sub(r"\s*\[[A-Za-z0-9_-]{11}\]$", "", path.stem).strip().lower()
            if stem == target:
                return str(path)
    return None


def make_partial_record_path(title: str, vid_id: str = "") -> tuple[str, str]:
    MUSIC_DIR.mkdir(parents=True, exist_ok=True)
    safe = sanitize_filename(title)
    tag = f" [{vid_id}]" if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid_id or "") else ""
    filename = f"{safe}{tag}.mka"
    # Staging in the destination directory keeps the final rename atomic on any filesystem.
    with tempfile.NamedTemporaryFile(prefix=".sawstream-", suffix=".partial.mka", dir=MUSIC_DIR, delete=False) as file:
        partial = file.name
    return partial, str(MUSIC_DIR / filename)


def commit_partial_recording(partial_path: str, final_path: str, completed: bool) -> bool:
    if not partial_path:
        return False
    try:
        if completed and os.path.getsize(partial_path) > 0:
            # Publish without clobbering a concurrent save or an existing file.
            os.link(partial_path, final_path)
            Path(partial_path).unlink(missing_ok=True)
            return True
    except OSError:
        pass
    try:
        Path(partial_path).unlink(missing_ok=True)
    except OSError:
        pass
    return False


def scan_offline_library() -> list[dict]:
    ensure_dirs()
    sources = [
        ("MUSIC", MUSIC_DIR, AUDIO_EXTS),
        ("VIDEO", VIDEO_DIR, VIDEO_EXTS),
        ("ANIME", ANIME_DIR, VIDEO_EXTS),
        ("MOVIE", MOVIE_DIR, VIDEO_EXTS),
    ]
    items = []
    for kind, folder, exts in sources:
        for p, stat in sorted(_local_media(folder, exts), key=lambda item: item[1].st_mtime, reverse=True):
            size = stat.st_size
            m = TAGGED_VIDEO.search(p.name)
            vid = m.group(1) if m else ""
            clean = re.sub(r"\s*\[[A-Za-z0-9_-]{11}\]$", "", p.stem)
            items.append({
                "kind": kind,
                "id": vid,
                "title": clean,
                "author": f"Offline ({kind.title()})",
                "duration": 0,
                "size": fmt_size(size),
                "thumbnail": "",
                "webpage_url": "",
                "local_path": str(p),
            })
    return items


def load_favorites() -> list[dict]:
    return _track_list(FAVORITES_FILE)


def load_history() -> list[dict]:
    return _track_list(HISTORY_FILE)


def _track_list(path: Path) -> list[dict]:
    rows = load_json(path, [])
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


@contextmanager
def _track_update(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield _track_list(path)


def _track_key(track: dict):
    return track.get("id") or track.get("webpage_url") or track.get("local_path") or track.get("title")


def _track_entry(track: dict) -> dict:
    return {
        "id": track.get("id", ""),
        "title": track.get("title", "Unknown"),
        "author": track.get("author", "Unknown"),
        "duration": track.get("duration", 0),
        "thumbnail": track.get("thumbnail", ""),
        "webpage_url": track.get("webpage_url", ""),
        "local_path": track.get("local_path", ""),
    }


def toggle_favorite(track: dict) -> bool:
    key = _track_key(track)
    with _track_update(FAVORITES_FILE) as favorites:
        remaining = [favorite for favorite in favorites if _track_key(favorite) != key]
        added = len(remaining) == len(favorites)
        if added:
            remaining.insert(0, _track_entry(track))
        save_json(FAVORITES_FILE, remaining[:250])
        return added


def record_history(track: dict) -> None:
    key = _track_key(track)
    entry = _track_entry(track)
    entry["played_at"] = int(time.time())
    with _track_update(HISTORY_FILE) as history:
        remaining = [previous for previous in history if _track_key(previous) != key]
        save_json(HISTORY_FILE, [entry, *remaining[:99]])


def save_queue(tracks, index):
    # Never store resolved stream URLs, headers, artwork or lyrics.
    keys = ("id", "title", "author", "duration", "thumbnail", "webpage_url", "local_path")
    rows = [{k: row[k] for k in keys if k in row} for row in tracks]
    save_json(CONFIG_DIR / "queue.json", {"tracks": rows, "index": index})


def load_queue():
    saved = load_json(CONFIG_DIR / "queue.json", {})
    rows = saved.get("tracks") if isinstance(saved, dict) else None
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and isinstance(row.get("title"), str)
        and isinstance(row.get("author"), str) for row in rows
    ):
        return [], 0
    index = saved.get("index")
    return rows, index if isinstance(index, int) and 0 <= index < len(rows) else 0
