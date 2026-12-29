"""Bounded metadata cache and per-host backoff for catalog requests."""

import hashlib
import threading
import time
from functools import wraps
from urllib.parse import urlsplit

from sawstream.storage import CACHE_DIR, load_json, save_json

_lock = threading.Lock()
_retry_after = {}


def mark_online(url):
    """A successful manual probe ends the host's cooldown immediately."""
    with _lock:
        _retry_after.pop(urlsplit(url).hostname, None)


def request(fetch, url, *args, **kwargs):
    host = urlsplit(url).hostname
    with _lock:
        if time.monotonic() < _retry_after.get(host, 0):
            raise ConnectionError(f"{host} cooling down")
    try:
        return fetch(url, *args, **kwargs)
    except (OSError, ValueError) as error:
        if getattr(error, "code", None) not in (400, 404):
            with _lock:
                _retry_after[host] = time.monotonic() + 90
        raise


def cached_feed(fetch):
    @wraps(fetch)
    def load(query="", *args, **kwargs):
        query = query.strip()
        key = repr((fetch.__name__, query, args, sorted(kwargs.items())))
        directory = CACHE_DIR / "catalog"
        path = directory / (hashlib.sha256(key.encode()).hexdigest() + ".json")
        cached = load_json(path, {})
        if not isinstance(cached, dict):
            cached = {}
        stamp = cached.get("time")
        age = time.time() - stamp if isinstance(stamp, (int, float)) else float("inf")
        old = cached.get("rows")
        width = 4 if fetch.__name__ == "fetch_yt_feed" else 5
        valid = old and isinstance(old, list) and all(
            isinstance(row, list) and len(row) == width and all(isinstance(v, str) for v in row)
            for row in old
        )
        if valid and 0 <= age < 300:
            return list(map(tuple, old)), f"{cached.get('source')} · CACHE"
        rows, source = fetch(query, *args, **kwargs)
        if rows:
            try:
                save_json(path, dict(time=time.time(), rows=rows, source=source))
                files = sorted(directory.glob("*.json"), key=lambda file: file.stat().st_mtime)
                for expired in files[:-100]:
                    expired.unlink(missing_ok=True)
            except OSError:
                pass
        elif valid and 0 <= age < 7 * 86400:
            return list(map(tuple, old)), f"OFFLINE CACHE · {int(age / 60)} min ago"
        return rows, source
    return load
