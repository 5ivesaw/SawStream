"""Read song records from Harmony Music's local favorites and recent-play boxes."""

import struct
import zlib
from pathlib import Path

from sawstream.storage import DATA_HOME


def _read_value(data: memoryview, pos: int, depth: int = 0):
    if depth > 24:
        raise ValueError("Nested Hive value")
    tag = data[pos]
    pos += 1
    if tag == 0:
        return None, pos
    if tag in (1, 2):
        value = struct.unpack_from("<d", data, pos)[0]
        return value, pos + 8
    if tag == 3:
        return bool(data[pos]), pos + 1
    if tag == 4:
        return _read_string(data, pos)
    if tag not in (9, 10, 11):
        raise ValueError(f"Unsupported Hive type {tag}")
    count = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    if count > len(data) - pos:
        raise ValueError("Truncated Hive collection")
    if tag == 11:
        mapping = {}
        for _ in range(count):
            key, pos = _read_value(data, pos, depth + 1)
            value, pos = _read_value(data, pos, depth + 1)
            mapping[key] = value
        return mapping, pos
    items = []
    for _ in range(count):
        value, pos = _read_string(data, pos) if tag == 9 else _read_value(data, pos, depth + 1)
        items.append(value)
    return items, pos


def _read_string(data: memoryview, pos: int):
    size = struct.unpack_from("<I", data, pos)[0]
    end = pos + 4 + size
    if end > len(data):
        raise ValueError("Truncated Hive string")
    return bytes(data[pos + 4:end]).decode(), end


def _read_box(path: Path) -> list[dict]:
    try:
        with path.open("rb") as file:
            data = memoryview(file.read(8 * 1024 * 1024 + 1))
        if len(data) > 8 * 1024 * 1024:
            return []
    except OSError:
        return []
    state = {}
    pos = 0
    while pos + 9 <= len(data):
        size = struct.unpack_from("<I", data, pos)[0]
        if not 9 <= size <= len(data) - pos:
            break
        end = pos + size
        frame = data[pos + 4:end - 4]
        start = pos
        pos = end
        if zlib.crc32(data[start:end - 4]) != struct.unpack_from("<I", data, end - 4)[0]:
            continue
        try:
            if frame[0] == 0:
                key = struct.unpack_from("<I", frame, 1)[0]
                offset = 5
            elif frame[0] == 1:
                offset = 2 + frame[1]
                key = bytes(frame[2:offset]).decode()
            else:
                continue
            if offset == len(frame):
                state.pop(key, None)
            else:
                value, _ = _read_value(frame, offset)
                if isinstance(value, dict):
                    state.pop(key, None)
                    state[key] = value
        except (IndexError, ValueError, TypeError, struct.error):
            continue
    return list(reversed(list(state.values())))


def harmony_tracks() -> tuple[list[dict], list[dict]]:
    root = DATA_HOME / "com.example.harmonymusic" / "db"
    return _read_box(root / "libfav.hive"), _read_box(root / "librp.hive")
