"""Find saved music before starting a network request."""

import re
import unicodedata
from pathlib import Path

from sawstream.music import english_feed, listening_profile
from sawstream.storage import AUDIO_EXTS, MUSIC_DIR, TAGGED_VIDEO, extract_vid_id


def _key(text):
    text = re.sub(r"\s*\((?:official (?:audio|music video|video)|lyrics)\)\s*$", "", text or "", flags=re.I)
    text = re.sub(r"\s*\[(?:official (?:audio|music video|video)|lyrics)\]\s*$", "", text, flags=re.I)
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.findall(r"\w+", text))


def _has_artist(artist):
    return bool(artist) and artist not in {
        "Local File", "Unknown", "YouTube", "Spotify", "Offline Library", "Offline (Music)",
    }


def _artist_key(artist):
    return _key(re.sub(r"\s*-\s*Topic$", "", artist or "", flags=re.I))


class SavedMusic:
    def __init__(self):
        favorites, recent = listening_profile()
        self.profile = {row["id"]: row for row in [*english_feed(), *recent, *favorites]}
        self.aliases = {extract_vid_id(row.get("webpage_url")): row["id"] for row in [*recent, *favorites]
                        if extract_vid_id(row.get("webpage_url"))}
        self.by_id = {}
        self.by_song = {}
        self.by_title = {}
        self.by_query = {}
        for path in sorted(MUSIC_DIR.rglob("*")):
            if path.suffix.lower() not in AUDIO_EXTS or path.name.startswith("."):
                continue
            try:
                if not path.is_file() or not path.stat().st_size:
                    continue
            except OSError:
                continue
            match = TAGGED_VIDEO.search(path.stem)
            video_id = match.group(1) if match else ""
            name = path.stem[:match.start()].strip() if match else path.stem
            artist, sep, title = name.partition(" - ")
            info = self.profile.get(video_id, {})
            track = {**info, "title": info.get("title") or (title if sep else name),
                     "author": info.get("author") or (artist if sep else "Local File"),
                     "local_path": str(path), "offline_id": video_id, "id": video_id, "duration": info.get("duration", 0)}
            if video_id:
                self.by_id.setdefault(video_id, track)
            title_key, artist_key = _key(track["title"]), _artist_key(track["author"])
            self.by_title.setdefault(title_key, []).append(track)
            if _has_artist(track["author"]):
                self.by_song.setdefault((title_key, artist_key), []).append(track)
            for query in {_key(name), title_key, f"{artist_key} {title_key}", f"{title_key} {artist_key}"}:
                self.by_query.setdefault(query, []).append(track)

    def search(self, query):
        candidates = self.by_query.get(_key(query), [])
        return candidates[0].copy() if len(candidates) == 1 else None

    def find(self, track):
        video_id = track.get("id") or extract_vid_id(track.get("webpage_url"))
        match = self.by_id.get(video_id) or self.by_id.get(self.aliases.get(video_id))
        profile = self.profile.get(video_id, {})
        if not match:
            title = profile.get("title") or track.get("title")
            artist = profile.get("author") or track.get("author")
            title_key = _key(title)
            candidates = self.by_song.get((title_key, _artist_key(artist)), [])
            if not candidates and _has_artist(artist):
                untagged = self.by_title.get(title_key, [])
                if len(untagged) == 1 and not _has_artist(untagged[0]["author"]):
                    candidates = untagged
            if len(candidates) == 1:
                match = candidates[0]
        path = track.get("local_path")
        if path and Path(path).is_file():
            match = match if match and match["local_path"] == path else {}
        if match or path and Path(path).is_file():
            match = match or {}
            result = {**track, **match}
            if not _has_artist(result.get("author")):
                artist = profile.get("author") or track.get("author")
                if _has_artist(artist):
                    result["author"] = artist
            if track.get("webpage_url"):
                result["webpage_url"] = track["webpage_url"]
            return result
        if track.get("local_path"):
            return {key: value for key, value in track.items() if key != "local_path"}
        return track.copy()
