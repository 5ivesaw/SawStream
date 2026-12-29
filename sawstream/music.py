"""YouTube Music search, the English Music feed, and seed-based radio."""

import random
import re
import time
import unicodedata
from contextlib import contextmanager
from urllib.parse import parse_qs, urlsplit

from sawstream.harmony import harmony_tracks
from sawstream.storage import (
    CACHE_DIR, extract_vid_id, load_favorites, load_history, load_json,
    load_radio_playlists, normalize_url, save_json, save_radio_playlists,
)

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
OTHER_LANGUAGE = re.compile(
    r"\b(?:hindi|tamil|telugu|punjabi|malayalam|kannada|bengali|bollywood|kollywood|"
    r"tollywood|sinhala)\b", re.I
)
NON_SONG = re.compile(r"\b(?:reaction|karaoke|tutorial|interview|hour loop)\b", re.I)

# A small English-language shelf is available instantly, including when search is down.
ENGLISH_HITS = (
    ("4NRXx6U8ABQ", "Blinding Lights", "The Weeknd"),
    ("OPf0YbXqDm0", "Uptown Funk", "Mark Ronson ft. Bruno Mars"),
    ("H5v3kku4y6Q", "As It Was", "Harry Styles"),
    ("eVTXPUF4Oz4", "In the End", "Linkin Park"),
    ("JGwWNGJdvx8", "Shape of You", "Ed Sheeran"),
    ("ZbZSe6N_BXs", "Happy", "Pharrell Williams"),
    ("CevxZvSJLk8", "Roar", "Katy Perry"),
    ("nfs8NYg7yQM", "Attention", "Charlie Puth"),
    ("PT2_F-1esPk", "Closer", "The Chainsmokers ft. Halsey"),
    ("fLexgOxsZu0", "The Lazy Song", "Bruno Mars"),
    ("VK_HYtqzfVQ", "Classic", "MKTO"),
    ("BPgEgaPk62M", "Viva la Vida", "Coldplay"),
)


def watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def track_from_video(video_id: str, title: str = "", author: str = "", **metadata) -> dict:
    return {
        "id": video_id, "title": title or "YouTube track", "author": author or "YouTube",
        "duration": 0, "thumbnail": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        "webpage_url": watch_url(video_id), **metadata,
    }


def _music_track(song: dict) -> dict | None:
    video_id = song.get("videoId") or song.get("id") or extract_vid_id(song.get("webpage_url") or "")
    if not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id) or not song.get("title"):
        return None
    artists = ", ".join(
        artist["name"] for artist in (song.get("artists") or [])
        if isinstance(artist, dict) and artist.get("name")
    )
    thumbs = [thumb["url"] for thumb in (song.get("thumbnails") or []) if isinstance(thumb, dict) and thumb.get("url")]
    seconds = song.get("duration_seconds") or song.get("duration") or song.get("length")
    try:
        seconds = sum(int(part) * 60**index for index, part in enumerate(reversed(str(seconds).split(":"))))
    except ValueError:
        seconds = 0
    track = track_from_video(video_id, song["title"], artists or song.get("author"), duration=seconds)
    if extract_vid_id(song.get("webpage_url")):
        track["webpage_url"] = song["webpage_url"]
    if song.get("local_path"):
        track["local_path"] = song["local_path"]
    if thumbs or song.get("thumbnail"):
        track["thumbnail"] = upgrade_music_thumb(thumbs[-1] if thumbs else song["thumbnail"])
    return track


def upgrade_music_thumb(url: str) -> str:
    if not url:
        return ""
    if "lh3.googleusercontent.com" in url:
        return re.sub(r"=w\d+-h\d+[^&]*$", "=w544-h544-l90-rj", url)
    return url


def music_cover_url(video_id: str = "", title: str = "", author: str = "") -> str:
    """Prefer official square album art from YouTube Music over video frames."""
    try:
        with _music_client() as client:
            if video_id and VIDEO_ID.fullmatch(video_id):
                info = client.get_song(video_id)
                thumbs = ((info or {}).get("videoDetails") or {}).get("thumbnail", {}).get("thumbnails") or []
                for thumb in reversed(thumbs):
                    url = thumb.get("url") or ""
                    if "lh3.googleusercontent.com" in url:
                        return upgrade_music_thumb(url)
            query = f"{author} {title}".strip() if author and author not in {"YouTube", "Unknown", "Local File", "Offline (Music)"} else title.strip()
            if query:
                rows = client.search(query, filter="songs", limit=1, ignore_spelling=False)
                if rows:
                    thumbs = rows[0].get("thumbnails") or []
                    if thumbs and thumbs[-1].get("url"):
                        return upgrade_music_thumb(thumbs[-1]["url"])
    except Exception:
        pass
    return ""


def english_candidate(track: dict) -> bool:
    # A metadata preference for discovery. Explicit searches bypass it.
    title = track["title"]
    if OTHER_LANGUAGE.search(title) or NON_SONG.search(title):
        return False
    letters = [char for char in title if char.isalpha()]
    return bool(letters) and all(
        "LATIN" in unicodedata.name(char, "") for char in letters
    )


def unique_tracks(tracks) -> list[dict]:
    unique = {}
    for track in tracks:
        if track:
            unique.setdefault(track["id"], track)
    return list(unique.values())


def english_feed() -> list[dict]:
    return [track_from_video(*item) for item in ENGLISH_HITS]


def extract_playlist_id(url: str) -> str:
    try:
        parsed = urlsplit(normalize_url(url))
        list_id = parse_qs(parsed.query).get("list", [""])[0].strip()
        if list_id:
            return list_id
    except ValueError:
        pass
    return ""


def fetch_playlist(url: str) -> dict:
    clean_url = normalize_url(url)
    playlist_id = extract_playlist_id(clean_url)
    title = ""
    tracks: list[dict] = []
    if playlist_id:
        try:
            with _music_client() as client:
                data = client.get_playlist(playlist_id, limit=200)
            title = (data or {}).get("title") or ""
            tracks = unique_tracks(_music_track(song) for song in (data or {}).get("tracks") or [])
        except Exception:
            tracks = []
    # YouTube Music can silently omit non-music videos from a public list.
    if not tracks or (playlist_id and urlsplit(clean_url).hostname != "music.youtube.com"):
        from sawstream.mirrors import extract_media_in_process

        try:
            extracted = extract_media_in_process(clean_url)
        except Exception:
            if not tracks:
                raise
        else:
            videos = unique_tracks(_music_track(song) for song in extracted)
            first, second = (videos, tracks) if len(videos) > len(tracks) else (tracks, videos)
            tracks = unique_tracks([*first, *second])
    if not tracks:
        raise RuntimeError(f"No playable tracks found in playlist: {url}")
    return {
        "id": playlist_id or clean_url,
        "url": clean_url,
        "title": title or (f"Playlist {playlist_id}" if playlist_id else clean_url),
        "tracks": tracks,
        "updated_at": int(time.time()),
    }


def add_radio_playlist(url: str) -> dict:
    entry = fetch_playlist(url)
    playlists = load_radio_playlists()
    playlists = [p for p in playlists if p.get("id") != entry["id"] and p.get("url") != entry["url"]]
    playlists.append(entry)
    save_radio_playlists(playlists)
    return entry


def remove_radio_playlist(selector: str) -> dict | None:
    playlists = load_radio_playlists()
    key = selector.strip()
    removed = None
    if key.isdigit():
        idx = int(key) - 1
        if 0 <= idx < len(playlists):
            removed = playlists.pop(idx)
    if removed is None:
        clean = normalize_url(key)
        pid = extract_playlist_id(clean)
        kept = []
        for item in playlists:
            if removed is None and (
                item.get("url") == clean
                or item.get("id") == key
                or (pid and item.get("id") == pid)
                or item.get("title", "").lower() == key.lower()
            ):
                removed = item
            else:
                kept.append(item)
        playlists = kept
    if removed is not None:
        save_radio_playlists(playlists)
    return removed


def refresh_radio_playlists() -> list[dict]:
    playlists = load_radio_playlists()
    refreshed = []
    for item in playlists:
        try:
            refreshed.append(fetch_playlist(item["url"]))
        except Exception:
            refreshed.append(item)
    save_radio_playlists(refreshed)
    return refreshed


def radio_playlist_tracks() -> list[dict]:
    tracks = []
    for item in load_radio_playlists():
        for song in item.get("tracks") or []:
            if parsed := _music_track(song):
                tracks.append(parsed)
    return unique_tracks(tracks)


def listening_profile() -> tuple[list[dict], list[dict]]:
    favorites, recent = harmony_tracks()
    playlist_songs = radio_playlist_tracks()
    return (
        unique_tracks([*playlist_songs, *(_music_track(song) for song in [*load_favorites(), *favorites])]),
        unique_tracks(_music_track(song) for song in [*recent, *load_history()]),
    )


def music_home() -> list[dict]:
    favorites, recent = listening_profile()
    picks = [track for track in unique_tracks([*recent, *favorites]) if english_candidate(track)]
    return unique_tracks([*english_feed(), *picks[:12]])


@contextmanager
def _music_client():
    from requests import Session
    from ytmusicapi import YTMusic

    class TimedSession(Session):
        def request(self, *args, **kwargs):
            kwargs["timeout"] = (3, 5)
            return super().request(*args, **kwargs)

    with TimedSession() as session:
        yield YTMusic(language="en", location="US", requests_session=session)


def search_music(query: str, limit: int = 20) -> list[dict]:
    with _music_client() as client:
        rows = client.search(query, filter="songs", limit=limit, ignore_spelling=False)
    return unique_tracks(_music_track(song) for song in rows)[:limit]


def choose_station(excluded: set[str]) -> tuple[dict, list[dict]]:
    favorites, recent = listening_profile()
    playlist_songs = [track for track in radio_playlist_tracks() if english_candidate(track)]
    favorites = [track for track in favorites if english_candidate(track)]
    recent = [track for track in recent if english_candidate(track)]
    personal = unique_tracks([*favorites, *recent])
    available = unique_tracks([*personal, *english_feed()])
    fresh_playlists = [track for track in playlist_songs if track["id"] not in excluded]
    fresh_personal = [track for track in personal if track["id"] not in excluded]
    fresh = [track for track in available if track["id"] not in excluded]
    if (fresh_playlists or playlist_songs) and random.random() < 0.55:
        pool = fresh_playlists or playlist_songs
    else:
        pool = fresh_personal or personal or fresh or available
    seed = random.choice(pool).copy()
    fallback = [track for track in (fresh or available) if track["id"] != seed["id"]]
    random.shuffle(fallback)
    return seed, fallback[:24]


def radio_tracks(seed: dict) -> list[dict]:
    cache = CACHE_DIR / "radio" / f"{seed['id']}.json"
    cached = load_json(cache, [])
    if not isinstance(cached, list):
        cached = []
    try:
        if cached and time.time() - cache.stat().st_mtime < 3600:
            return random.sample(cached, len(cached))
    except OSError:
        pass
    try:
        with _music_client() as client:
            result = client.get_watch_playlist(videoId=seed["id"], radio=True, limit=25)
        tracks = [
            track for track in unique_tracks(_music_track(song) for song in result.get("tracks", []))
            if track["id"] != seed["id"] and english_candidate(track)
        ][:25]
    except Exception:
        return random.sample(cached, len(cached))
    if tracks:
        try:
            save_json(cache, tracks)
        except OSError:
            pass
    queue = tracks or cached
    return random.sample(queue, len(queue))
