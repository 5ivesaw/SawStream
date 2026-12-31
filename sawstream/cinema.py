"""Movie and television library. Remote records never supply local paths."""
from dataclasses import dataclass
import hashlib
import re
from pathlib import Path
from urllib.parse import quote

from sawstream import catalog
from sawstream.mirrors import CINEMETA_MIRRORS, http_json
from sawstream.storage import CONFIG_DIR, VIDEO_EXTS, fmt_dur, fmt_size, load_json, save_json

QUALITY = ("Auto", "1080", "720", "480")
SUBS = {"Auto": "", "English": "eng", "Spanish": "spa", "French": "fra", "German": "deu",
        "Hindi": "hin", "Japanese": "jpn", "Off": ""}
SHOW_ID = re.compile(r"(?:[0-9]+(?::tt[0-9]+)?|tt[0-9]+)")
EPISODE = re.compile(r"(?i)\bS(\d{1,3})E(\d{1,4})\b")


@dataclass(frozen=True)
class Entry:
    title: str
    year: str
    score: str
    label: str
    query: str
    show_id: str = ""
    path: Path | None = None

    @property
    def cells(self):
        return self.title, self.year, self.score, self.label

    @property
    def key(self):
        return self.show_id.split(":")[-1] or (self.query.casefold(), self.year)

    @property
    def bookmark(self):
        return [*self.cells, self.query, self.show_id]


def watchlist():
    records = load_json(CONFIG_DIR / "watchlist.json", [])
    if not isinstance(records, list):
        return []
    return [Entry(*r) for r in records if isinstance(r, list) and len(r) == 6
            and all(isinstance(v, str) for v in r) and r[4] and (not r[5] or SHOW_ID.fullmatch(r[5]))]


def toggle(entry):
    records = watchlist()
    remaining = [item for item in records if item.key != entry.key]
    added = len(remaining) == len(records)
    if added:
        remaining.insert(0, entry)
    save_json(CONFIG_DIR / "watchlist.json", [item.bookmark for item in remaining])
    return added


def _cinemeta_series(query, episodes):
    # TVmaze IDs are numeric. Only an IMDb identifier can address a Cinemeta series.
    if episodes and not re.fullmatch(r"tt[0-9]+", query):
        return [], "Episode guide unavailable"
    search = "/search=" + quote(query, safe="") if query else ""
    route = f"/meta/series/{query}.json" if episodes else f"/catalog/series/top{search}.json"
    for host in CINEMETA_MIRRORS:
        try:
            data = http_json(host + route)
            items = data["meta"]["videos"] if episodes else data["metas"]
            rows = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                name = item.get("name") or item.get("title")
                if not isinstance(name, str) or not name.strip():
                    continue
                score = item.get("imdbRating")
                rating = f"{score}/10" if score else "—"
                if episodes:
                    season, number = item.get("season"), item.get("episode")
                    if not all(isinstance(n, int) and n > 0 for n in (season, number)):
                        continue
                    code = f"S{season:02}E{number:02}"
                    rows.append((f"{code}  {name}", str(item.get("released") or "—")[:10],
                                 rating, "—", code))
                elif re.fullmatch(r"tt[0-9]+", str(item.get("id"))):
                    rows.append((name, str(item.get("releaseInfo") or "—")[:4], rating,
                                 ", ".join((item.get("genres") or [])[:2]) or "TV", item["id"]))
            if rows:
                if episodes:
                    rows.sort(key=lambda r: tuple(map(int, re.findall(r"[0-9]+", r[4]))))
                return rows, "Cinemeta"
        except (ValueError, OSError, KeyError, AttributeError, TypeError):
            continue
    return [], "No matching episodes" if episodes else "No shows found"


@catalog.cached_feed
def tv_feed(query="", *, episodes=False):
    base = "https://api.tvmaze.com"
    if episodes:
        if not SHOW_ID.fullmatch(query):
            raise ValueError("Invalid series ID")
        if query.startswith("tt"):
            return _cinemeta_series(query, True)
        url = f"{base}/shows/{query.split(':')[0]}/episodes"
    else:
        url = f"{base}/search/shows?q={quote(query, safe='')}" if query else f"{base}/shows?page=0"
    rows = []
    try:
        data = http_json(url, timeout=6)
        for result in data:
            if not isinstance(result, dict):
                continue
            item = result.get("show", result)
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            title = item["name"].strip()
            if not title:
                continue
            score = (item.get("rating") or {}).get("average")
            rating = f"{score}/10" if score else "—"
            if episodes:
                season, number = item.get("season"), item.get("number")
                if not isinstance(season, int) or not isinstance(number, int):
                    continue
                code = f"S{season:02}E{number:02}"
                rows.append((f"{code}  {title}", item.get("airdate") or "—", rating,
                             f"{item['runtime']} min" if item.get("runtime") else "—", code))
            elif isinstance(item.get("id"), int):
                identifier = str(item["id"])
                imdb = (item.get("externals") or {}).get("imdb")
                if isinstance(imdb, str) and re.fullmatch(r"tt[0-9]+", imdb):
                    identifier += ":" + imdb
                rows.append((title, (item.get("premiered") or "—")[:4], rating,
                             ", ".join((item.get("genres") or [])[:2]) or "TV", identifier))
    except (ValueError, OSError, AttributeError, TypeError):
        pass
    if rows:
        return rows, "TVmaze"
    return _cinemeta_series(query.split(":")[-1] if episodes else query, episodes)


def resume_dir(path):
    return CONFIG_DIR / "resume" / hashlib.sha256(str(path.resolve()).encode()).hexdigest()


def progress(path):
    try:
        for file in resume_dir(path).glob("*"):
            if file.is_file() and file.stat().st_size < 8192:
                match = re.search(r"^start=([0-9.]+)$", file.read_text(encoding="utf8"), re.M)
                if match:
                    return file.stat().st_mtime, float(match[1])
    except (OSError, ValueError):
        pass
    return 0, 0


def local_entries(root, continuing=False, *, positions=True, recursive=True):
    items = []
    paths = root.rglob("*") if recursive else root.glob("*")
    for path in paths:
        if path.suffix.lower() not in VIDEO_EXTS or path.is_symlink() or path.name.startswith("."):
            continue
        try:
            if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
                continue
            size = path.stat().st_size
        except OSError:
            continue
        stamp, seconds = progress(path) if positions else (0, 0)
        if not size or (continuing and not seconds):
            continue
        title = str(path.relative_to(root).with_suffix(""))
        entry = Entry(title, fmt_dur(seconds) if seconds else "—", fmt_size(size),
                      "Resume" if seconds else path.suffix[1:].upper(), path.stem, path=path)
        items.append((stamp, entry))
    def order(pair):
        return tuple(int(v) if i % 2 else v for i, v in enumerate(re.split(r"(\d+)", pair[1].title.casefold())))
    items.sort(key=(lambda pair: -pair[0]) if continuing else order)
    return [entry for _, entry in items]


def _normalize(value):
    return re.sub(r"[\W_]+", " ", value.casefold()).strip()


def _identity(root, path):
    """Parse a series name and a numeric episode without guessing from a title."""
    match = EPISODE.search(path.stem.replace("_", " "))
    if not match:
        return None
    name = _normalize(path.stem[:match.start()])
    if not name:
        for parent in reversed(path.relative_to(root).parts[:-1]):
            candidate = _normalize(parent)
            if candidate and not re.fullmatch(r"(?:season|s) *\d+", candidate):
                name = candidate
                break
    if name:
        return name, int(match[1]), int(match[2])
    return None


def _unique(matches):
    return matches[0] if len(matches) == 1 else None


def series_files(root, title, year):
    """Index the whole show once, preferring exact year matches for remakes."""
    target = _normalize(title)
    dated = f"{target} {year}" if year.isdigit() else None
    groups = {}
    for item in local_entries(root, positions=False):
        key = _identity(root, item.path)
        if key and key[0] in (target, dated):
            name, season, number = key
            groups.setdefault((season, number), {}).setdefault(name, []).append(item.path)
    return {key: _unique(options.get(dated) or options[target]) for key, options in groups.items()}


def guide(root, series, feed):
    files = series_files(root, series.query, series.year)
    rows = []
    for title, date, rating, duration, code in feed:
        match = EPISODE.fullmatch(code)
        if not match:
            continue
        path = files.get((int(match[1]), int(match[2])))
        if path:
            _, seconds = progress(path)
            duration = "↻ " + fmt_dur(seconds) if seconds else "Local"
        rows.append(Entry(title, date, rating, duration, series.query, path=path))
    return rows


def match_local(root, title, year="", episode=""):
    target = _normalize(title)
    if not target:
        return None
    if episode:
        match = EPISODE.fullmatch(episode)
        if match:
            return series_files(root, title, year).get((int(match[1]), int(match[2])))
        return None
    matches, dated = [], []
    for item in local_entries(root, positions=False):
        name = _normalize(item.path.stem)
        if year.isdigit() and name == target + " " + year:
            dated.append(item.path)
        elif name == target:
            matches.append(item.path)
    return _unique(dated or matches)


def season_files(root, first):
    """Keep a contiguous run in one directory, even from a filtered view."""
    identity = _identity(root, first)
    if not identity:
        return [first]
    show, season, number = identity
    candidates = {}
    for item in local_entries(first.parent, positions=False, recursive=False):
        key = _identity(root, item.path)
        if key and key[:2] == (show, season) and key[2] > number:
            candidates.setdefault(key[2], []).append(item.path)
    paths = [first]
    while len(candidates.get(number + 1, [])) == 1:
        number += 1
        paths.append(candidates[number][0])
    return paths


def player_args(path, subs, following=()):
    args = ["--no-terminal", "--resume-playback=yes", "--save-position-on-quit=yes",
            "--watch-later-options=start", "--sub-auto=fuzzy"]
    if subs == "Off":
        args.append("--sid=no")
    elif SUBS.get(subs):
        args.append("--slang=" + SUBS[subs])
    for item in (path, *following):
        directory = resume_dir(item)
        directory.mkdir(parents=True, exist_ok=True)
        option = f"--watch-later-dir={directory}"
        if not following:
            return [*args, option, "--", str(item)]
        # mpv file-local options give every playlist entry its own resume file.
        args.extend(["--{", option, str(item.absolute()), "--}"])
    return args


def helper_args(helper, title, quality, subs, download=False):
    args = [helper]
    if quality in QUALITY[1:]:
        args.extend(["-q", quality])
    if subs == "Off":
        args.append("-n")
    elif SUBS.get(subs):
        args.extend(["-l", subs.lower()])
    if title is None:
        return [*args, "-c"]
    if download:
        args.append("-d")
    return [*args, "--", title]
