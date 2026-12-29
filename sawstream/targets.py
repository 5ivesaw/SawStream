"""Resolve user-entered paths, searches and links to queue entries."""

import re
import shlex
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from sawstream.music import track_from_video
from sawstream.storage import AUDIO_EXTS, extract_vid_id, is_url, normalize_url


def clean_dropped_text(raw: str) -> str:
    first = next((line.strip() for line in raw.splitlines() if line.strip()), "")
    if re.match(r'^[\'"]?(?:[A-Za-z]:[\\/]|\\\\)', first):
        return first.strip('"\'')
    if re.match(r"^file:///[A-Za-z]:/", first):
        return unquote(first[8:])
    try:
        parts = shlex.split(first)
        if len(parts) == 1:
            first = parts[0]
    except ValueError:
        pass
    return unquote(first[7:]) if first.startswith("file://") else first


def resolve_local_drop(path: str) -> list[dict]:
    try:
        source = Path(path).expanduser().absolute()
        files = sorted(source.iterdir()) if source.is_dir() else [source]
        tracks = []
        for file in files:
            if file.suffix.lower() not in AUDIO_EXTS or not file.is_file():
                continue
            match = re.search(r"\s*\[([A-Za-z0-9_-]{11})\]$", file.stem)
            tracks.append({
                "id": match.group(1) if match else "",
                "title": file.stem[:match.start()] if match else file.stem,
                "author": "Local File", "duration": 0,
                "thumbnail": "", "webpage_url": "", "local_path": str(file),
            })
        return tracks
    except OSError:
        return []


def resolve_target(raw: str) -> list[dict]:
    from sawstream.mirrors import extract_media_in_process, fetch_yt_feed

    target = clean_dropped_text(raw)
    if not target:
        return []
    local = resolve_local_drop(target)
    if local:
        return local
    if target.startswith(("/", "./", "../", "~/", "\\")) or re.match(r"^[A-Za-z]:[\\/]", target):
        raise ValueError("No playable audio at that path")
    if is_url(target):
        url = normalize_url(target)
        video_id = extract_vid_id(url)
        playlist = parse_qs(urlsplit(url).query).get("list")
        if video_id and not playlist:
            return [track_from_video(video_id, webpage_url=url)]
        return extract_media_in_process(url)
    from sawstream.library import SavedMusic

    if saved := SavedMusic().search(target):
        return [saved]
    rows, _ = fetch_yt_feed(target, music_only=True)
    return [track_from_video(extract_vid_id(url), title, author) for title, author, _, url in rows[:15]]
