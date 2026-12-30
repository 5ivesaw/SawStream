import json
import os
from sawstream import __version__, catalog
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import yt_dlp

from sawstream.storage import extract_vid_id, fmt_dur, normalize_url

HEADERS = {"User-Agent": f"Mozilla/5.0 SawStream/{__version__}"}

def _hosts(name, defaults):
    value = os.getenv("SAWSTREAM_" + name, ",".join(defaults))
    return list(dict.fromkeys(host.strip().rstrip("/") for host in value.split(",")
                              if re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]+)?/?", host.strip())))[:6]


PIPED_MIRRORS = _hosts("PIPED", ["https://api.piped.private.coffee", "https://pipedapi.ducks.party"])
INVIDIOUS_MIRRORS = _hosts("INVIDIOUS", ["https://invidious.materialio.us"])
CINEMETA_MIRRORS = _hosts("CINEMETA", ["https://v3-cinemeta.strem.io", "https://cinemeta-live.strem.io"])


def http_json(url, data=None, timeout=4):
    return catalog.request(_json_request, url, data, timeout)


def _json_request(url: str, data: bytes | None = None, timeout: int = 4):
    req = urllib.request.Request(url, data=data, headers=HEADERS)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read(4_000_001)
        if len(body) > 4_000_000:
            raise ValueError("Oversized catalog response")
        return json.loads(body)


def parse_spotify_url(url: str) -> list[dict]:
    clean_url = normalize_url(url).split("?")[0]
    embed_url = re.sub(
        r"open\.spotify\.com/(?:intl-[a-z]+/)?(track|album|playlist)/",
        r"open.spotify.com/embed/\1/",
        clean_url,
    )
    tracks = []
    try:
        req = urllib.request.Request(embed_url, headers=HEADERS)
        html = urllib.request.urlopen(req, timeout=8).read().decode("utf-8", "ignore")
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
        if m:
            data = json.loads(m.group(1))
            entity = data.get("props", {}).get("pageProps", {}).get("state", {}).get("data", {}).get("entity", {})
            cover = ""
            imgs = (entity.get("coverArt") or {}).get("sources") or (entity.get("visualIdentity") or {}).get("image") or []
            if imgs:
                cover = imgs[0].get("url", "")
            if "trackList" in entity:
                for t in entity["trackList"]:
                    title = t.get("title", "Unknown")
                    artist = t.get("subtitle", "Spotify")
                    dur = int((t.get("duration") or 0) / 1000)
                    tracks.append({
                        "id": "",
                        "title": title,
                        "author": artist,
                        "duration": dur,
                        "thumbnail": cover,
                        "webpage_url": f"ytsearch1:{title} {artist} audio",
                    })
            elif entity.get("name") or entity.get("title"):
                title = entity.get("name") or entity.get("title")
                artists = ", ".join(a.get("name", "") for a in entity.get("artists", [])) or entity.get("subtitle", "Spotify")
                dur = int((entity.get("duration") or 0) / 1000)
                tracks.append({
                    "id": "",
                    "title": title,
                    "author": artists,
                    "duration": dur,
                    "thumbnail": cover,
                    "webpage_url": f"ytsearch1:{title} {artists} audio",
                })
    except Exception:
        pass

    if not tracks:
        try:
            oembed = http_json(f"https://open.spotify.com/oembed?url={urllib.parse.quote(clean_url)}", timeout=6)
            title = oembed.get("title", "")
            if title:
                tracks.append({
                    "id": "",
                    "title": title,
                    "author": "Spotify",
                    "duration": 0,
                    "thumbnail": oembed.get("thumbnail_url", ""),
                    "webpage_url": f"ytsearch1:{title} audio",
                })
        except Exception:
            pass
    return tracks


def extract_media_in_process(url: str) -> list[dict]:
    """Fast, bounded in-process extraction for single URLs, playlists, and Spotify links."""
    url = normalize_url(url)
    if "open.spotify.com" in url:
        return parse_spotify_url(url)

    # Cap playlist size at 100 so YouTube infinite Radio Mixes (&list=RD...) never hang forever
    opts = {
        "retries": 1,
        "extractor_retries": 1,
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "ignoreerrors": True,
        "socket_timeout": 10,
        "playlistend": 100,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        return []

    entries = info.get("entries")
    if entries:
        out = []
        for e in entries:
            if not e:
                continue
            vid = e.get("id") or extract_vid_id(e.get("url") or "")
            web_url = e.get("webpage_url") or e.get("url") or (f"https://www.youtube.com/watch?v={vid}" if vid else "")
            if not web_url:
                continue
            if not web_url.startswith("http") and vid:
                web_url = f"https://www.youtube.com/watch?v={vid}"
            out.append({
                "id": vid,
                "title": e.get("title") or "Unknown Track",
                "author": e.get("uploader") or e.get("channel") or "YouTube",
                "duration": e.get("duration") or 0,
                "thumbnail": e.get("thumbnail") or (f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else ""),
                "webpage_url": web_url,
            })
        return out

    vid = info.get("id") or extract_vid_id(url)
    return [{
        "id": vid,
        "title": info.get("title") or "Unknown Track",
        "author": info.get("uploader") or info.get("channel") or "YouTube",
        "duration": info.get("duration") or 0,
        "thumbnail": info.get("thumbnail") or (f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else ""),
        "webpage_url": info.get("webpage_url") or url,
    }]


def resolve_audio_stream(webpage_url: str, *, retry=False) -> dict | None:
    # Prefer HLS on Windows. A failed first load should try a different transport.
    hls = "bestaudio[protocol^=m3u8]/best[protocol^=m3u8]/bestaudio/best"
    direct_format = "bestaudio[protocol=https]/bestaudio/best"
    preferred = hls if (os.name == "nt") != retry else direct_format
    try:
        direct = _extract_audio(webpage_url, preferred)
        if direct:
            return direct
    except yt_dlp.utils.DownloadError:
        pass
    video = extract_vid_id(webpage_url)
    if not video and webpage_url.startswith("ytsearch1:"):
        rows, _ = fetch_yt_feed(webpage_url.split(":", 1)[1], music_only=True)
        if rows:
            video = extract_vid_id(rows[0][-1])
    if video:
        return _extract_audio(f"https://music.youtube.com/watch?v={video}", "best[acodec!=none]/bestaudio")
    return None


def playback_headers(source, headers):
    # mpv applies custom headers to every HLS segment, including redirected hosts.
    host = (urllib.parse.urlsplit(source).hostname or "").rstrip(".")
    if host == "googlevideo.com" or host.endswith(".googlevideo.com"):
        return {}
    return headers or {}


def _extract_audio(webpage_url, preferred="bestaudio/best"):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "format": preferred,
        "noplaylist": True,
        "skip_download": True,
        "socket_timeout": 7,
        "retries": 0,
        "extractor_retries": 0,
    }
    if os.name == "nt" and preferred.startswith("bestaudio[protocol^=m3u8]"):
        opts["extractor_args"] = {"youtube": {"player_client": ["android_vr", "web_safari"]}}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(webpage_url, download=False)
        if info and "entries" in info:
            info = next((entry for entry in (info["entries"] or []) if entry), None)
    if not info or not info.get("url"):
        return None
    vid = info.get("id") or extract_vid_id(webpage_url)
    return {
        "id": vid,
        "stream_url": info["url"],
        "http_headers": playback_headers(info["url"], info.get("http_headers")),
        "title": info.get("track") or info.get("title") or "Unknown Track",
        "author": info.get("artist") or info.get("uploader") or info.get("channel") or "Unknown",
        "duration": info.get("duration") or 0,
        "thumbnail": info.get("thumbnail") or (f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else ""),
        "webpage_url": info.get("webpage_url") or webpage_url,
    }


def _mirror_search(base, term, piped, *, probe=False):
    route = "/search?filter=videos&q=" if piped else "/api/v1/search?type=video&q="
    fetch = _json_request if probe else http_json
    data = fetch(base + route + urllib.parse.quote(term, safe=""), timeout=5 if probe else 3)
    entries = data.get("items", []) if piped else data
    rows = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        video = item.get("videoId") or urllib.parse.parse_qs(
            urllib.parse.urlsplit(item.get("url") or "").query).get("v", [""])[0]
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", str(video)) or not isinstance(item.get("title"), str):
            continue
        rows.append((item["title"], str(item.get("uploaderName") or item.get("author") or "YouTube"),
                     fmt_dur(item.get("duration") or item.get("lengthSeconds")),
                     f"https://www.youtube.com/watch?v={video}"))
    return rows[:20]


@catalog.cached_feed
def fetch_yt_feed(query: str = "", music_only: bool = False) -> tuple[list, str]:
    from sawstream.music import music_home, search_music

    query = query.strip()
    if not query:
        tracks = music_home()
        rows = [(track["title"], track["author"], fmt_dur(track["duration"]), track["webpage_url"]) for track in tracks]
        return rows, "ENGLISH PICKS"
    if music_only:
        try:
            tracks = search_music(query)
            if tracks:
                rows = [(track["title"], track["author"], fmt_dur(track["duration"]), track["webpage_url"]) for track in tracks]
                return rows, "YOUTUBE MUSIC"
        except Exception:
            pass

    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "socket_timeout": 7,
        "retries": 0,
        "extractor_retries": 0,
    }
    term = f"{query} official audio" if music_only else query
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            result = ydl.extract_info(f"ytsearch20:{term}", download=False) or {}
            rows = [
                (row.get("title") or "Unknown", row.get("channel") or row.get("uploader") or "YouTube",
                 fmt_dur(row.get("duration")), f"https://www.youtube.com/watch?v={row['id']}")
                for row in result.get("entries", []) if row and row.get("id")
            ]
        if rows:
            return rows, "YOUTUBE"
    except (yt_dlp.utils.DownloadError, OSError, ValueError):
        pass
    for piped, hosts in ((True, PIPED_MIRRORS), (False, INVIDIOUS_MIRRORS)):
        for host in hosts:
            try:
                rows = _mirror_search(host, term, piped)
                if rows:
                    return rows, urllib.parse.urlsplit(host).hostname
            except (OSError, ValueError, TypeError, AttributeError):
                continue
    return [], "YOUTUBE UNAVAILABLE"


def _mal_search(query, *, probe=False):
    params = urllib.parse.urlencode({"type": "anime", "keyword": query})
    fetch = _json_request if probe else http_json
    data = fetch("https://myanimelist.net/search/prefix.json?" + params)
    rows = []
    for category in data["categories"]:
        if category.get("type") != "anime":
            continue
        for item in category["items"]:
            title = item.get("name")
            if not isinstance(title, str) or not title:
                continue
            info = item.get("payload") or {}
            rows.append((title[:56], str(info.get("episodes") or "?"),
                         str(info.get("score") or "--"), str(info.get("status") or "--"), title))
    return rows[:25]


@catalog.cached_feed
def fetch_anime_feed(query: str = ""):
    try:
        if query:
            gql = """query ($s: String) { Page(perPage: 25) { media(search: $s, type: ANIME, sort: POPULARITY_DESC) { title { romaji english } episodes averageScore status } } }"""
            payload = json.dumps({"query": gql, "variables": {"s": query}}).encode()
        else:
            gql = """query { Page(perPage: 25) { media(type: ANIME, sort: TRENDING_DESC) { title { romaji english } episodes averageScore status } } }"""
            payload = json.dumps({"query": gql}).encode()
        raw = http_json("https://graphql.anilist.co", data=payload, timeout=6)
        out = []
        for it in raw["data"]["Page"]["media"]:
            t = it["title"].get("english") or it["title"].get("romaji") or "Unknown"
            out.append((t[:56], str(it.get("episodes") or "?"), f"{it.get('averageScore')}%" if it.get("averageScore") else "--", it.get("status") or "UNKNOWN", t))
        if out:
            return out, "ANILIST GRAPHQL"
    except Exception:
        pass

    if query:
        try:
            rows = _mal_search(query)
            if rows:
                return rows, "MYANIMELIST"
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass

    try:
        params = {"page[limit]": 20, **({"filter[text]": query} if query else {"sort": "-userCount"})}
        data = http_json("https://kitsu.io/api/edge/anime?" + urllib.parse.urlencode(params))
        out = []
        for item in data["data"]:
            anime = item["attributes"]
            title = anime.get("canonicalTitle")
            if title:
                out.append((title[:56], str(anime.get("episodeCount") or "?"),
                            str(anime.get("averageRating") or "--"), str(anime.get("status") or "--"), title))
        if out:
            return out, "KITSU"
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return [], "ANIME MIRRORS FAILED"


def _cinemeta_url(host, query):
    search = "/search=" + urllib.parse.quote(query, safe="") if query else ""
    return f"{host}/catalog/movie/top{search}.json"


def _movie_rows(data):
    rows = []
    for item in data["metas"]:
        if not isinstance(item, dict) or item.get("type") != "movie":
            continue
        title = item.get("name")
        if not isinstance(title, str) or not title.strip():
            continue
        year = str(item.get("releaseInfo") or item.get("year") or "—")[:4]
        rating = item.get("imdbRating")
        genres = item.get("genres") or []
        genre = ", ".join(str(g) for g in genres[:2]) if isinstance(genres, list) else ""
        rows.append((title, year, f"{rating}/10" if rating else "—", genre or "Movie", title))
        if len(rows) == 25:
            break
    return rows


@catalog.cached_feed
def fetch_movies_feed(query: str = ""):
    if query:
        try:
            slug = urllib.parse.quote(query.lower().replace(" ", "_"), safe="")
            data = http_json(f"https://v3.sg.media-imdb.com/suggestion/{slug[0]}/{slug}.json")
            rows = [(m["l"][:52], str(m.get("y", "")), "--", str(m.get("q", "")), m["l"])
                    for m in data["d"] if m.get("l") and str(m.get("id")).startswith("tt")]
            if rows:
                return rows, "IMDb"
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    for host in CINEMETA_MIRRORS:
        try:
            rows = _movie_rows(http_json(_cinemeta_url(host, query)))
            if rows:
                return rows, f"Cinemeta · {urllib.parse.urlsplit(host).hostname}"
        except (OSError, ValueError, KeyError, TypeError):
            continue

    try:
        url = f"https://api.tvmaze.com/search/shows?q={urllib.parse.quote(query)}" if query else "https://api.tvmaze.com/shows?page=0"
        out = []
        for item in http_json(url, timeout=5)[:25]:
            s = item.get("show", item)
            out.append((s.get("name", "Unknown")[:52], (s.get("premiered") or "----")[:4], f"{(s.get('rating') or {}).get('average') or '--'}/10", ", ".join((s.get("genres") or [])[:2])[:22], s.get("name", "")))
        if out:
            return out, "TVMAZE API"
    except Exception:
        pass
    return [], "MOVIE MIRRORS FAILED"


def ping_all_mirrors() -> list[tuple[str, str, str, str]]:
    # Use public metadata probes, never the user's query or listening history.
    endpoints = [
        ("ANILIST", "https://graphql.anilist.co", b'{"query":"{Media(id:1,type:ANIME){id}}"}', lambda d: d["data"]["Media"]["id"]),
        ("MYANIMELIST", "https://myanimelist.net", None, None),
        ("KITSU", "https://kitsu.io/api/edge/anime?page%5Blimit%5D=1", None, lambda d: d["data"][0]["attributes"]["canonicalTitle"]),
        ("IMDb", "https://v3.sg.media-imdb.com/suggestion/m/matrix.json", None, lambda d: d["d"][0]["l"]),
        ("TVMAZE", "https://api.tvmaze.com/shows/1", None, lambda d: d["name"]),
    ]
    endpoints.extend(("Cinemeta", _cinemeta_url(host, "The Matrix"), None, _movie_rows)
                     for host in CINEMETA_MIRRORS)
    endpoints.extend(("PIPED", host, None, None) for host in PIPED_MIRRORS)
    endpoints.extend(("INVIDIOUS", host, None, None) for host in INVIDIOUS_MIRRORS)

    def probe(item):
        service, url, payload, valid = item
        start = time.monotonic()
        try:
            if service == "MYANIMELIST":
                ok = _mal_search("akira", probe=True)
            elif service in ("PIPED", "INVIDIOUS"):
                ok = _mirror_search(url, "nasa", service == "PIPED", probe=True)
            else:
                ok = valid(_json_request(url, payload, timeout=5))
            if ok:
                catalog.mark_online(url)
            status = "ONLINE" if ok else "INVALID"
        except urllib.error.HTTPError as error:
            status = f"HTTP {error.code}"
        except OSError:
            status = "OFFLINE"
        except (KeyError, ValueError, TypeError, IndexError, AttributeError):
            status = "INVALID"
        return service, urllib.parse.urlsplit(url).hostname, status, f"{int((time.monotonic()-start)*1000)} ms"

    with ThreadPoolExecutor(max_workers=10) as pool:
        return list(pool.map(probe, endpoints))
