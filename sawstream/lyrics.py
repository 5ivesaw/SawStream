"""Multi-source synchronized lyrics engine with cross-source timeline alignment."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import re
import statistics
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

from sawstream.storage import LYRICS_CACHE, load_json, save_json

USER_AGENT = "SawStream/2.6 (https://github.com/fivesaw/SawStream)"
SCHEMA_VERSION = 2
CACHE_TTL_NEGATIVE = 6 * 3600  # retry failed lookups after 6 hours
OFFSETS_FILE = LYRICS_CACHE / "offsets.json"

GENERIC_ARTISTS = {
    "", "youtube", "unknown", "local file", "offline library",
    "offline (music)", "offline (video)", "offline (anime)", "offline (movies)",
    "various artists",
}

NOISE_BRACKETS = re.compile(
    r"\s*[\(\[]"
    r"[^\)\]]*(?:"
    r"official|music\s*video|lyric|audio|hd|4k|hq|uhd|mv|m/v|explicit|clean|"
    r"remaster|full\s*(?:song|audio|hd)|visuali[sz]er|topic|bonus\s*track|"
    r"album\s*version|radio\s*edit|single\s*version|sped\s*up|slowed|"
    r"video\s*clip|clip\s*officiel|sub\s*espa[ñn]ol|cc\b"
    r")[^\)\]]*[\)\]]",
    re.I,
)
FEAT_RE = re.compile(r"\s*[\(\[]?\s*(?:feat\.?|ft\.?|featuring)\s+[^\)\]]+[\)\]]?", re.I)
TOPIC_SUFFIX = re.compile(r"\s*-\s*topic$", re.I)
VEVO_SUFFIX = re.compile(r"(?:\s*official)?\s*vevo$", re.I)
NON_ALNUM = re.compile(r"[^a-z0-9\u00c0-\u024f\u0400-\u04ff\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]+")
CREDIT_LINE_RE = re.compile(
    r"^(?:作词|作曲|编曲|制作人|混音|母带|录音|和声|吉他|贝斯|鼓|弦乐|监制|出品|"
    r"词|曲|演唱|歌手|词曲|原唱|翻唱|统筹|文案|视觉|企划|宣传|发行|"
    r"lyricist|composer|arranger|producer|written\s+by|composed\s+by|arranged\s+by|"
    r"mixed\s+by|mastered\s+by|lyrics\s+by|music\s+by|vocals\s+by)\s*[:：]",
    re.I,
)
LRC_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
ELRC_WORD_RE = re.compile(r"<(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?>")
LRC_META_RE = re.compile(r"^\[([a-zA-Z]{2,8}):([^\]]*)\]$")
YRC_LINE_RE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
YRC_WORD_RE = re.compile(r"\((\d+),(\d+),\d+\)([^(]*)")
CAPTION_NOISE_RE = re.compile(r"^[\[\(]\s*(?:music|applause|laughter|cheering|instrumental|♪|♫|\s)+\s*[\]\)]$", re.I)


@dataclass
class LyricWord:
    start_ms: int
    end_ms: int
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {"start_ms": self.start_ms, "end_ms": self.end_ms, "text": self.text}


@dataclass
class LyricLine:
    start_ms: int
    end_ms: int
    text: str
    words: list[LyricWord] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "text": self.text,
            "words": [w.to_dict() for w in self.words],
        }


@dataclass
class LyricCandidate:
    source: str
    synced: bool
    word_synced: bool
    lines: list[LyricLine]
    duration_ms: int = 0
    matched_title: str = ""
    matched_artist: str = ""
    video_locked: bool = False  # True when tied directly to the playing YouTube videoId
    leading_silence_ms: int = 0


def _norm(text: str) -> str:
    return NON_ALNUM.sub(" ", (text or "").lower()).strip()


def _token_similarity(a: str, b: str) -> float:
    ta = set(_norm(a).split())
    tb = set(_norm(b).split())
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    if inter == 0:
        return 0.0
    return (2.0 * inter) / (len(ta) + len(tb))


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", _norm(text))


def _artist_matches(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if _token_similarity(a, b) >= 0.45:
        return True
    ca, cb = _compact(a), _compact(b)
    if not ca or not cb:
        return False
    return ca == cb or (len(ca) >= 4 and ca in cb) or (len(cb) >= 4 and cb in ca)


def clean_metadata(title: str, artist: str) -> tuple[str, str]:
    """Strip YouTube video noise and infer artist from 'Artist - Title' or 'Title - Artist'."""
    raw_title = (title or "").strip()
    raw_artist = (artist or "").strip()
    was_channel_like = bool(VEVO_SUFFIX.search(raw_artist) or TOPIC_SUFFIX.search(raw_artist))

    if raw_artist.lower() in GENERIC_ARTISTS:
        raw_artist = ""
    raw_artist = TOPIC_SUFFIX.sub("", raw_artist).strip()
    raw_artist = VEVO_SUFFIX.sub("", raw_artist).strip()
    raw_artist = re.sub(r"\s*official$", "", raw_artist, flags=re.I).strip()

    # Strip bracket noise first so "In The End [Official HD Video] - Linkin Park" splits cleanly
    stripped_title = NOISE_BRACKETS.sub("", raw_title).strip(" -–—|")
    stripped_title = re.sub(r"\s+", " ", stripped_title).strip() or raw_title

    for sep in (" - ", " – ", " — ", " | "):
        if sep in stripped_title:
            left, right = stripped_title.split(sep, 1)
            left, right = left.strip(), right.strip()
            if left and right:
                if not raw_artist:
                    raw_artist, stripped_title = left, right
                    break
                if _artist_matches(left, raw_artist):
                    # Prefer the properly-spaced artist name from the title over "systemofadown"
                    if " " in left and " " not in raw_artist:
                        raw_artist = left
                    stripped_title = right
                    break
                if _artist_matches(right, raw_artist):
                    if " " in right and " " not in raw_artist:
                        raw_artist = right
                    stripped_title = left
                    break
                if was_channel_like:
                    raw_artist, stripped_title = left, right
                    break

    clean_title = NOISE_BRACKETS.sub("", stripped_title).strip(" -–—|")
    clean_title = re.sub(r"\s+", " ", clean_title).strip() or raw_title
    clean_artist = re.sub(r"\s+", " ", raw_artist).strip()
    return clean_title, clean_artist


def _strip_feat(text: str) -> str:
    stripped = FEAT_RE.sub("", text or "").strip(" -–—")
    return re.sub(r"\s+", " ", stripped).strip() or (text or "").strip()


def _parse_ts_ms(minutes: str, seconds: str, frac: str | None) -> int:
    ms = (int(minutes) * 60 + int(seconds)) * 1000
    if frac:
        if len(frac) == 1:
            ms += int(frac) * 100
        elif len(frac) == 2:
            ms += int(frac) * 10
        else:
            ms += int(frac[:3])
    return ms


def _parse_ttml_time(raw: str | None) -> int | None:
    if not raw:
        return None
    s = raw.strip()
    if s.endswith("ms"):
        try:
            return int(round(float(s[:-2])))
        except ValueError:
            return None
    if s.endswith("s"):
        try:
            return int(round(float(s[:-1]) * 1000))
        except ValueError:
            return None
    parts = s.split(":")
    try:
        if len(parts) == 1:
            return int(round(float(parts[0]) * 1000))
        if len(parts) == 2:
            return int(round((int(parts[0]) * 60 + float(parts[1])) * 1000))
        if len(parts) == 3:
            return int(round((int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])) * 1000))
    except ValueError:
        return None
    return None


def _is_credit_line(text: str, start_ms: int) -> bool:
    t = text.strip()
    if not t:
        return True
    # Strip pure instrumental markers (e.g. YTMusic "[0..31230] ♪") so intros stay clean
    if re.fullmatch(r"[♪♫•·.\s\-–—]+", t):
        return True
    if CREDIT_LINE_RE.match(t):
        return True
    # Filter early NetEase/KuGou metadata banners ("Artist - Title") in first 2s
    if start_ms <= 2000 and (" - " in t or "：" in t) and any(k in t for k in ("作词", "作曲", "编曲", "演唱", "制作")):
        return True
    return False


def synthesize_words(text: str, start_ms: int, end_ms: int) -> list[LyricWord]:
    """Generate natural rhythm-weighted word timings from line-level timestamps."""
    tokens = [tok for tok in text.split() if tok]
    if not tokens:
        return []
    span = max(end_ms - start_ms, len(tokens) * 120)
    if len(tokens) == 1:
        return [LyricWord(start_ms, start_ms + span, tokens[0])]

    weights: list[float] = []
    for tok in tokens:
        base = max(1.8, float(len(re.sub(r"[^A-Za-z0-9\u00c0-\u024f\u3040-\u9fff]", "", tok))) + 0.8)
        # Slightly longer hold on comma/clause endings
        if tok.endswith((",", ";", ":", "—", "–")):
            base += 1.5
        elif tok.endswith((".", "!", "?")):
            base += 2.0
        weights.append(base)
    total = sum(weights) or 1.0
    words: list[LyricWord] = []
    cursor = float(start_ms)
    for idx, (tok, w) in enumerate(zip(tokens, weights)):
        dur = (span * w) / total
        w_start = int(round(cursor))
        w_end = end_ms if idx == len(tokens) - 1 else int(round(cursor + dur))
        if w_end <= w_start:
            w_end = w_start + 60
        words.append(LyricWord(w_start, w_end, tok))
        cursor += dur
    return words


def finalize_lines(lines: list[LyricLine], duration_ms: int = 0) -> list[LyricLine]:
    """Sort, deduplicate, bound end_ms, and guarantee per-word timing arrays."""
    cleaned: list[LyricLine] = []
    for line in sorted(lines, key=lambda l: (l.start_ms, l.end_ms)):
        text = re.sub(r"\s+", " ", html.unescape(line.text or "")).strip()
        if not text or _is_credit_line(text, line.start_ms):
            continue
        if cleaned and cleaned[-1].start_ms == line.start_ms and cleaned[-1].text == text:
            continue
        cleaned.append(LyricLine(
            start_ms=max(0, int(line.start_ms)),
            end_ms=max(0, int(line.end_ms)),
            text=text,
            words=list(line.words),
        ))

    for i, line in enumerate(cleaned):
        next_start = cleaned[i + 1].start_ms if i + 1 < len(cleaned) else (
            duration_ms if duration_ms > line.start_ms else line.start_ms + 4500
        )
        had_native_end = line.end_ms > line.start_ms
        if not had_native_end:
            # Cap line hold at 5.5s so instrumental breaks stay crisp.
            line.end_ms = min(next_start, line.start_ms + 5500)
            if line.end_ms <= line.start_ms:
                line.end_ms = line.start_ms + 1400
        elif i + 1 < len(cleaned) and line.end_ms > next_start + 400:
            line.end_ms = max(line.start_ms + 300, next_start)

        if line.words:
            # Clamp and sanitize native words
            fixed_words: list[LyricWord] = []
            for j, w in enumerate(line.words):
                wt = re.sub(r"\s+", " ", html.unescape(w.text or "")).strip()
                if not wt:
                    continue
                ws = max(0, int(w.start_ms))
                we = int(w.end_ms)
                if we <= ws:
                    nxt = line.words[j + 1].start_ms if j + 1 < len(line.words) else line.end_ms
                    we = max(ws + 80, min(nxt, ws + 800))
                fixed_words.append(LyricWord(ws, we, wt))
            if fixed_words:
                line.words = fixed_words
                line.start_ms = min(line.start_ms, line.words[0].start_ms)
                line.end_ms = max(line.end_ms, line.words[-1].end_ms)
            else:
                word_end = _natural_vocal_end(line.text, line.start_ms, line.end_ms, had_native_end)
                line.words = synthesize_words(line.text, line.start_ms, word_end)
        else:
            # For line-synced sources (LRC), NEVER stretch words across a long
            # instrumental gap after the singer finishes — cap synthesis to natural singing speed!
            word_end = _natural_vocal_end(line.text, line.start_ms, line.end_ms, had_native_end)
            line.words = synthesize_words(line.text, line.start_ms, word_end)

    return cleaned


def _natural_vocal_end(text: str, start_ms: int, line_end_ms: int, had_native_end: bool) -> int:
    """Cap synthesized word sweep to realistic vocal pacing instead of stretching over riffs."""
    gap = max(300, line_end_ms - start_ms)
    if had_native_end:
        return line_end_ms
    n_words = max(1, len(text.split()))
    n_chars = len(text)
    # ~65ms/char + 85ms/word matches typical sung vocal speed (e.g. 30 chars/6 words -> ~2.46s)
    natural = max(750, int(n_chars * 65 + n_words * 85))
    return start_ms + min(gap, natural)


def parse_lrc(raw: str, *, duration_ms: int = 0) -> tuple[list[LyricLine], bool, int]:
    """Parse standard LRC and Enhanced LRC (<mm:ss.xx> word timestamps)."""
    lines: list[LyricLine] = []
    offset_ms = 0
    word_synced = False

    for raw_line in (raw or "").splitlines():
        s = raw_line.strip()
        if not s:
            continue
        meta = LRC_META_RE.match(s)
        if meta and not LRC_TAG_RE.match(s):
            if meta.group(1).lower() == "offset":
                try:
                    offset_ms = int(meta.group(2).strip())
                except ValueError:
                    pass
            continue

        tags = list(LRC_TAG_RE.finditer(s))
        if not tags:
            continue
        body = s[tags[-1].end():].strip()
        if not body:
            continue

        # Check for Enhanced LRC inline word timestamps <mm:ss.xx>
        word_tags = list(ELRC_WORD_RE.finditer(body))
        if word_tags:
            word_synced = True
            for tag in tags:
                base_start = max(0, _parse_ts_ms(tag.group(1), tag.group(2), tag.group(3)) - offset_ms)
                parsed_words: list[LyricWord] = []
                full_parts: list[str] = []
                for idx, wt in enumerate(word_tags):
                    w_start = max(0, _parse_ts_ms(wt.group(1), wt.group(2), wt.group(3)) - offset_ms)
                    end_pos = word_tags[idx + 1].start() if idx + 1 < len(word_tags) else len(body)
                    chunk = body[wt.end():end_pos]
                    stripped = chunk.strip()
                    if not stripped:
                        continue
                    w_end = (
                        max(w_start + 60, _parse_ts_ms(word_tags[idx + 1].group(1), word_tags[idx + 1].group(2), word_tags[idx + 1].group(3)) - offset_ms)
                        if idx + 1 < len(word_tags)
                        else w_start + 500
                    )
                    # Split multi-word chunks cleanly
                    subtokens = stripped.split()
                    if len(subtokens) == 1:
                        parsed_words.append(LyricWord(w_start, w_end, stripped))
                    else:
                        parsed_words.extend(synthesize_words(stripped, w_start, w_end))
                    full_parts.append(stripped)
                if full_parts:
                    l_end = parsed_words[-1].end_ms if parsed_words else 0
                    lines.append(LyricLine(base_start, l_end, " ".join(full_parts), parsed_words))
        else:
            clean_body = re.sub(r"<[^>]+>", "", body).strip()
            if not clean_body:
                continue
            for tag in tags:
                ts = max(0, _parse_ts_ms(tag.group(1), tag.group(2), tag.group(3)) - offset_ms)
                lines.append(LyricLine(ts, 0, clean_body))

    return finalize_lines(lines, duration_ms=duration_ms), word_synced, offset_ms


def parse_ttml(ttml_xml: str) -> tuple[list[LyricLine], bool, int, int]:
    """Parse Apple Music / BetterLyrics TTML (Word-level and Line-level)."""
    try:
        root = ET.fromstring(ttml_xml)
    except ET.ParseError:
        return [], False, 0, 0

    def local_tag(el: ET.Element) -> str:
        return el.tag.rsplit("}", 1)[-1] if "}" in el.tag else el.tag

    def get_attr(el: ET.Element, name: str) -> str | None:
        if name in el.attrib:
            return el.attrib[name]
        for k, v in el.attrib.items():
            if k.rsplit("}", 1)[-1] == name:
                return v
        return None

    timing_attr = (get_attr(root, "timing") or "").lower()
    word_synced = timing_attr == "word"
    duration_ms = 0
    leading_silence_ms = 0

    for el in root.iter():
        tag = local_tag(el)
        if tag == "body":
            dur = _parse_ttml_time(get_attr(el, "dur"))
            if dur:
                duration_ms = dur
        elif tag == "iTunesMetadata":
            ls = _parse_ttml_time(get_attr(el, "leadingSilence"))
            if ls:
                leading_silence_ms = ls

    lines: list[LyricLine] = []
    for p in root.iter():
        if local_tag(p) != "p":
            continue
        p_begin = _parse_ttml_time(get_attr(p, "begin"))
        p_end = _parse_ttml_time(get_attr(p, "end"))
        if p_begin is None:
            continue

        # Collect timed child spans (skipping background vocal wrappers x-bg)
        raw_spans: list[tuple[int, int, str, bool]] = []
        has_timed_spans = False

        for child in list(p):
            if local_tag(child) != "span":
                continue
            role = (get_attr(child, "role") or "").lower()
            if role in {"x-bg", "x-translation", "x-roman"}:
                continue
            s_begin = _parse_ttml_time(get_attr(child, "begin"))
            s_end = _parse_ttml_time(get_attr(child, "end"))
            txt = "".join(child.itertext())
            tail = child.tail or ""
            if s_begin is not None and txt:
                has_timed_spans = True
                raw_spans.append((s_begin, s_end or (s_begin + 300), txt, bool(tail and tail[0].isspace())))

        if has_timed_spans:
            word_synced = True
            # Merge adjacent syllable spans that have NO whitespace between them
            # e.g. <span>f</span><span>a</span><span>ll</span> -> "fall"
            merged_words: list[LyricWord] = []
            need_new_word = True
            for s_begin, s_end, txt, ends_with_space in raw_spans:
                starts_with_space = txt[:1].isspace()
                piece = txt.strip()
                if not piece:
                    need_new_word = True
                    continue
                if need_new_word or starts_with_space or not merged_words:
                    merged_words.append(LyricWord(s_begin, max(s_end, s_begin + 50), piece))
                else:
                    prev = merged_words[-1]
                    prev.text += piece
                    prev.end_ms = max(prev.end_ms, s_end)
                need_new_word = ends_with_space or txt[-1:].isspace()

            full_text = " ".join(w.text for w in merged_words).strip()
            if full_text:
                end_ms = p_end if (p_end and p_end > p_begin) else merged_words[-1].end_ms
                lines.append(LyricLine(p_begin, end_ms, full_text, merged_words))
        else:
            # Line-timed paragraph: collect direct text excluding x-bg/x-translation spans
            parts: list[str] = []
            if p.text:
                parts.append(p.text)
            for child in list(p):
                role = (get_attr(child, "role") or "").lower()
                if role not in {"x-bg", "x-translation", "x-roman"}:
                    parts.append("".join(child.itertext()))
                if child.tail:
                    parts.append(child.tail)
            full_text = re.sub(r"\s+", " ", "".join(parts)).strip()
            if full_text:
                lines.append(LyricLine(p_begin, p_end or 0, full_text))

    return finalize_lines(lines, duration_ms=duration_ms), word_synced, duration_ms, leading_silence_ms


def parse_yrc(yrc_text: str, *, duration_ms: int = 0) -> list[LyricLine]:
    """Parse NetEase YRC word-by-word format: [start,dur](wstart,wdur,0)word."""
    lines: list[LyricLine] = []
    for raw_line in (yrc_text or "").splitlines():
        s = raw_line.strip()
        if not s or s.startswith("{"):
            continue
        m = YRC_LINE_RE.match(s)
        if not m:
            continue
        l_start = int(m.group(1))
        l_dur = int(m.group(2))
        body = m.group(3)
        merged_words: list[LyricWord] = []
        need_new_word = True
        for wm in YRC_WORD_RE.finditer(body):
            ws = int(wm.group(1))
            wd = int(wm.group(2))
            raw_tok = wm.group(3)
            if not raw_tok:
                continue
            starts_space = raw_tok[:1].isspace()
            ends_space = raw_tok[-1:].isspace()
            piece = raw_tok.strip()
            if not piece:
                need_new_word = True
                continue
            we = max(ws + wd, ws + 50)
            if need_new_word or starts_space or not merged_words:
                merged_words.append(LyricWord(ws, we, piece))
            else:
                prev = merged_words[-1]
                prev.text += piece
                prev.end_ms = max(prev.end_ms, we)
            need_new_word = ends_space

        full_text = " ".join(w.text for w in merged_words).strip()
        if full_text and not _is_credit_line(full_text, l_start):
            lines.append(LyricLine(l_start, l_start + l_dur, full_text, merged_words))

    return finalize_lines(lines, duration_ms=duration_ms)


def parse_plain_lyrics(text: str, duration_ms: int) -> list[LyricLine]:
    """Distribute unsynced plain lyrics gracefully across track duration."""
    raw_lines = [
        re.sub(r"\s+", " ", ln).strip()
        for ln in (text or "").splitlines()
    ]
    raw_lines = [ln for ln in raw_lines if ln and not re.fullmatch(r"\[.*\]", ln)]
    if not raw_lines:
        return []
    total_ms = duration_ms if duration_ms >= 20_000 else max(len(raw_lines) * 3500, 120_000)
    start_pad = int(total_ms * 0.08)
    end_pad = int(total_ms * 0.94)
    usable = max(end_pad - start_pad, len(raw_lines) * 1500)
    weights = [max(4, len(ln)) for ln in raw_lines]
    w_sum = sum(weights) or 1
    lines: list[LyricLine] = []
    cursor = float(start_pad)
    for ln, w in zip(raw_lines, weights):
        span = (usable * w) / w_sum
        ls = int(round(cursor))
        le = int(round(cursor + span))
        lines.append(LyricLine(ls, le, ln))
        cursor += span
    return finalize_lines(lines, duration_ms=total_ms)


# ── Local & Embedded Sources ─────────────────────────────────────────────────

def _fetch_local(track: dict, duration_ms: int) -> LyricCandidate | None:
    local_path = track.get("local_path")
    if not local_path:
        return None
    p = Path(local_path)
    if not p.is_file():
        return None

    # 1. Sidecar .lrc next to audio file
    lrc_path = p.with_suffix(".lrc")
    if lrc_path.is_file():
        try:
            raw = lrc_path.read_text(encoding="utf-8", errors="ignore")
            lines, word_synced, _ = parse_lrc(raw, duration_ms=duration_ms)
            if lines:
                return LyricCandidate(
                    source="local-lrc", synced=True, word_synced=word_synced,
                    lines=lines, duration_ms=duration_ms, video_locked=True,
                )
        except OSError:
            pass

    # 2. Embedded tags via mutagen
    try:
        import mutagen

        audio = mutagen.File(str(p))
        if audio and audio.tags:
            # Look for ID3 SYLT first
            for key, val in audio.tags.items():
                if str(key).startswith("SYLT") and hasattr(val, "text"):
                    lines = []
                    for chunk, ts in val.text:
                        t = str(chunk).strip()
                        if t:
                            lines.append(LyricLine(int(ts), 0, t))
                    lines = finalize_lines(lines, duration_ms=duration_ms)
                    if lines:
                        return LyricCandidate(
                            source="embedded-sylt", synced=True, word_synced=False,
                            lines=lines, duration_ms=duration_ms, video_locked=True,
                        )
            # Look for USLT / LYRICS / ©lyr (may contain LRC or plain text)
            for tag_key in ("LYRICS", "lyrics", "©lyr", "UNSYNCEDLYRICS"):
                raw = audio.tags.get(tag_key)
                if raw:
                    text = raw[0] if isinstance(raw, list) else str(raw)
                    if text:
                        lrc_lines, ws, _ = parse_lrc(str(text), duration_ms=duration_ms)
                        if lrc_lines:
                            return LyricCandidate(
                                source="embedded-lrc", synced=True, word_synced=ws,
                                lines=lrc_lines, duration_ms=duration_ms, video_locked=True,
                            )
                        plain = parse_plain_lyrics(str(text), duration_ms)
                        if plain:
                            return LyricCandidate(
                                source="embedded-plain", synced=False, word_synced=False,
                                lines=plain, duration_ms=duration_ms, video_locked=True,
                            )
    except Exception:
        pass
    return None


# ── Online Providers ─────────────────────────────────────────────────────────

def _fetch_betterlyrics(title: str, artist: str, duration_s: int) -> LyricCandidate | None:
    """Apple Music word/line TTML via BetterLyrics API."""
    if not title or not artist:
        return None
    params: dict[str, Any] = {"s": title, "a": artist}
    if duration_s > 0:
        params["d"] = duration_s
    try:
        resp = requests.get(
            "https://lyrics-api.boidu.dev/getLyrics",
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=(3, 5),
        )
        if resp.status_code != 200:
            # Retry once with feat stripped if different
            alt_title = _strip_feat(title)
            if alt_title != title:
                params["s"] = alt_title
                resp = requests.get(
                    "https://lyrics-api.boidu.dev/getLyrics",
                    params=params,
                    headers={"User-Agent": USER_AGENT},
                    timeout=(3, 4),
                )
        if resp.status_code != 200:
            return None
        ttml = (resp.json() or {}).get("ttml") or ""
        if not ttml:
            return None
        lines, word_synced, dur_ms, leading_silence = parse_ttml(ttml)
        if not lines:
            return None
        return LyricCandidate(
            source="betterlyrics",
            synced=True,
            word_synced=word_synced,
            lines=lines,
            duration_ms=dur_ms or duration_s * 1000,
            matched_title=title,
            matched_artist=artist,
            leading_silence_ms=leading_silence,
        )
    except Exception:
        return None


def _fetch_binimum(title: str, artist: str, duration_s: int) -> LyricCandidate | None:
    """Studio Apple Music / lrc.red TTML catalog via lyrics-api.binimum.org."""
    if not title or not artist:
        return None
    params: dict[str, Any] = {"title": title, "artist": artist}
    if duration_s > 0:
        params["duration"] = duration_s
    try:
        resp = requests.get(
            "https://lyrics-api.binimum.org/v2/lyrics/get",
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=(2.5, 4.5),
        )
        if resp.status_code != 200:
            return None
        results = (resp.json() or {}).get("results") or []
        if not results:
            return None
        best = None
        best_score = -1e9
        for item in results[:8]:
            if not isinstance(item, dict) or not item.get("lyricsUrl"):
                continue
            t_name = item.get("track_name") or item.get("song_name") or ""
            a_name = item.get("artist_name") or ""
            t_sim = _token_similarity(title, t_name)
            a_sim = _token_similarity(artist, a_name) if artist else 0.5
            if t_sim < 0.50 or (artist and not _artist_matches(artist, a_name) and a_sim < 0.35):
                continue
            item_dur = int(item.get("duration") or 0)
            score = t_sim * 55.0 + a_sim * 35.0
            if (item.get("timing_type") or "").lower() == "word":
                score += 25.0
            if duration_s > 0 and item_dur > 0:
                diff = abs(item_dur - duration_s)
                if diff <= 2:
                    score += 30.0
                elif diff <= 5:
                    score += 14.0
                elif diff > 15:
                    score -= 25.0
            if score > best_score:
                best_score = score
                best = item
        if not best:
            return None
        r2 = requests.get(best["lyricsUrl"], headers={"User-Agent": USER_AGENT}, timeout=(2.5, 4.5))
        if r2.status_code != 200 or not r2.text.strip():
            return None
        lines, word_synced, dur_ms, leading_silence = parse_ttml(r2.text)
        if len(lines) < 4:
            return None
        return LyricCandidate(
            source="binimum",
            synced=True,
            word_synced=word_synced,
            lines=lines,
            duration_ms=dur_ms or int(best.get("duration") or duration_s) * 1000,
            matched_title=best.get("track_name") or title,
            matched_artist=best.get("artist_name") or artist,
            leading_silence_ms=leading_silence,
        )
    except Exception:
        return None


def _fetch_netease(title: str, artist: str, duration_s: int) -> LyricCandidate | None:
    """NetEase Cloud Music: supports native word-by-word YRC and line LRC."""
    query = f"{artist} {title}".strip() if artist else title.strip()
    if not query:
        return None
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
        "Referer": "https://music.163.com/",
    }
    try:
        resp = requests.post(
            "https://music.163.com/api/cloudsearch/pc",
            data={"s": query, "type": 1, "limit": 6},
            headers=headers,
            timeout=(3, 5),
        )
        if resp.status_code != 200:
            return None
        songs = ((resp.json() or {}).get("result") or {}).get("songs") or []
        if not songs:
            return None

        # Pick best matching song by title, artist, and duration
        best_song = None
        best_score = -1e9
        for song in songs:
            s_name = song.get("name") or ""
            s_artists = " ".join(a.get("name") or "" for a in (song.get("ar") or []))
            s_dur_ms = int(song.get("dt") or 0)
            t_sim = _token_similarity(title, s_name)
            a_sim = _token_similarity(artist, s_artists) if artist else 0.5
            if t_sim < 0.35:
                continue
            if artist and a_sim < 0.25:
                continue
            score = t_sim * 50.0 + a_sim * 35.0
            if duration_s > 0 and s_dur_ms > 0:
                diff = abs(s_dur_ms / 1000.0 - duration_s)
                if diff <= 2.0:
                    score += 30.0
                elif diff <= 5.0:
                    score += 15.0
                elif diff > 15.0:
                    score -= 20.0
            if score > best_score:
                best_score = score
                best_song = (song, s_name, s_artists, s_dur_ms)

        if not best_song:
            return None
        song, s_name, s_artists, s_dur_ms = best_song
        r2 = requests.get(
            "https://music.163.com/api/song/lyric",
            params={"id": song["id"], "lv": 1, "yv": 1, "tv": -1},
            headers=headers,
            timeout=(3, 5),
        )
        if r2.status_code != 200:
            return None
        data = r2.json() or {}
        yrc_raw = ((data.get("yrc") or {}).get("lyric") or "").strip()
        if yrc_raw:
            lines = parse_yrc(yrc_raw, duration_ms=s_dur_ms or duration_s * 1000)
            if len(lines) >= 4:
                return LyricCandidate(
                    source="netease-yrc",
                    synced=True,
                    word_synced=True,
                    lines=lines,
                    duration_ms=s_dur_ms or duration_s * 1000,
                    matched_title=s_name,
                    matched_artist=s_artists,
                )
        lrc_raw = ((data.get("lrc") or {}).get("lyric") or "").strip()
        if lrc_raw:
            lines, ws, _ = parse_lrc(lrc_raw, duration_ms=s_dur_ms or duration_s * 1000)
            if len(lines) >= 4:
                return LyricCandidate(
                    source="netease-lrc",
                    synced=True,
                    word_synced=ws,
                    lines=lines,
                    duration_ms=s_dur_ms or duration_s * 1000,
                    matched_title=s_name,
                    matched_artist=s_artists,
                )
    except Exception:
        return None
    return None


def _fetch_lrclib(title: str, artist: str, duration_s: int, album: str = "") -> LyricCandidate | None:
    """LRCLIB exact duration match + fuzzy search fallback."""
    headers = {"User-Agent": USER_AGENT}
    candidates_raw: list[dict] = []

    if title and artist:
        params: dict[str, Any] = {"track_name": title, "artist_name": artist}
        if album:
            params["album_name"] = album
        if duration_s > 0:
            params["duration"] = duration_s
        try:
            r = requests.get("https://lrclib.net/api/get", params=params, headers=headers, timeout=(3, 5))
            if r.status_code == 200:
                item = r.json()
                if isinstance(item, dict) and (item.get("syncedLyrics") or item.get("plainLyrics")):
                    candidates_raw.append(item)
        except Exception:
            pass

    if not any(c.get("syncedLyrics") for c in candidates_raw):
        query = f"{artist} {title}".strip() if artist else title.strip()
        if query:
            try:
                r = requests.get(
                    "https://lrclib.net/api/search",
                    params={"q": query},
                    headers=headers,
                    timeout=(3, 5),
                )
                if r.status_code == 200 and isinstance(r.json(), list):
                    candidates_raw.extend(r.json()[:10])
            except Exception:
                pass

    best: tuple[float, LyricCandidate] | None = None
    for item in candidates_raw:
        if not isinstance(item, dict) or item.get("instrumental"):
            continue
        t_name = item.get("trackName") or ""
        a_name = item.get("artistName") or ""
        t_sim = _token_similarity(title, t_name)
        a_sim = _token_similarity(artist, a_name) if artist else 0.5
        if t_sim < 0.35:
            continue
        if artist and a_sim < 0.25:
            continue
        item_dur_ms = int(round(float(item.get("duration") or 0) * 1000))
        synced_raw = (item.get("syncedLyrics") or "").strip()
        plain_raw = (item.get("plainLyrics") or "").strip()

        if synced_raw:
            lines, ws, _ = parse_lrc(synced_raw, duration_ms=item_dur_ms or duration_s * 1000)
            if len(lines) < 3:
                continue
            cand = LyricCandidate(
                source="lrclib",
                synced=True,
                word_synced=ws,
                lines=lines,
                duration_ms=item_dur_ms,
                matched_title=t_name,
                matched_artist=a_name,
            )
            score = 50.0 + (20.0 if ws else 0.0) + t_sim * 30.0 + a_sim * 20.0
        elif plain_raw:
            lines = parse_plain_lyrics(plain_raw, item_dur_ms or duration_s * 1000)
            if not lines:
                continue
            cand = LyricCandidate(
                source="lrclib-plain",
                synced=False,
                word_synced=False,
                lines=lines,
                duration_ms=item_dur_ms,
                matched_title=t_name,
                matched_artist=a_name,
            )
            score = 10.0 + t_sim * 25.0 + a_sim * 15.0
        else:
            continue

        if duration_s > 0 and item_dur_ms > 0:
            diff = abs(item_dur_ms / 1000.0 - duration_s)
            if diff <= 1.5:
                score += 35.0
            elif diff <= 3.5:
                score += 20.0
            elif diff <= 7.0:
                score += 8.0
            elif diff > 15.0:
                score -= 20.0

        if best is None or score > best[0]:
            best = (score, cand)

    return best[1] if best else None


def _fetch_ytmusic(video_id: str, duration_s: int) -> LyricCandidate | None:
    """YouTube Music TimedLyrics keyed directly to the exact YouTube videoId."""
    if not video_id or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        return None
    try:
        from sawstream.music import _music_client

        with _music_client() as client:
            watch = client.get_watch_playlist(videoId=video_id)
            browse_id = (watch or {}).get("lyrics")
            if not browse_id:
                return None
            lyr = client.get_lyrics(browse_id, timestamps=True)
        if not isinstance(lyr, dict):
            return None
        has_ts = bool(lyr.get("hasTimestamps"))
        raw = lyr.get("lyrics")
        if has_ts and isinstance(raw, list):
            lines: list[LyricLine] = []
            for entry in raw:
                text = getattr(entry, "text", None) if not isinstance(entry, dict) else entry.get("text")
                start = getattr(entry, "start_time", None) if not isinstance(entry, dict) else entry.get("start_time")
                end = getattr(entry, "end_time", None) if not isinstance(entry, dict) else entry.get("end_time")
                if text and start is not None:
                    lines.append(LyricLine(int(start), int(end or 0), str(text)))
            lines = finalize_lines(lines, duration_ms=duration_s * 1000)
            if len(lines) >= 3:
                return LyricCandidate(
                    source="ytmusic",
                    synced=True,
                    word_synced=False,
                    lines=lines,
                    duration_ms=duration_s * 1000,
                    video_locked=True,
                )
        elif isinstance(raw, str) and raw.strip():
            lines = parse_plain_lyrics(raw, duration_s * 1000)
            if lines:
                return LyricCandidate(
                    source="ytmusic-plain",
                    synced=False,
                    word_synced=False,
                    lines=lines,
                    duration_ms=duration_s * 1000,
                    video_locked=True,
                )
    except Exception:
        return None
    return None


def _fetch_kugou(title: str, artist: str, duration_s: int) -> LyricCandidate | None:
    """KuGou synced LRC provider."""
    keyword = f"{artist} - {title}".strip(" -") if artist else title.strip()
    if not keyword:
        return None
    params: dict[str, Any] = {"ver": 1, "man": "yes", "client": "mobi", "keyword": keyword}
    if duration_s > 0:
        params["duration"] = duration_s * 1000
    try:
        r = requests.get("https://krcs.kugou.com/search", params=params, headers={"User-Agent": USER_AGENT}, timeout=(3, 5))
        if r.status_code != 200:
            return None
        cands = (r.json() or {}).get("candidates") or []
        if not cands:
            return None
        # Choose candidate with closest duration and reasonable name match
        best_c = None
        best_score = -1e9
        for c in cands[:6]:
            c_song = c.get("song") or ""
            c_singer = c.get("singer") or ""
            t_sim = _token_similarity(title, c_song)
            if t_sim < 0.35:
                continue
            a_sim = _token_similarity(artist, c_singer) if artist else 0.5
            if artist and a_sim < 0.2:
                continue
            c_dur = int(c.get("duration") or 0)
            score = t_sim * 40.0 + a_sim * 30.0 + float(c.get("score") or 0) * 0.2
            if duration_s > 0 and c_dur > 0:
                diff = abs(c_dur / 1000.0 - duration_s)
                if diff <= 2.0:
                    score += 30.0
                elif diff <= 5.0:
                    score += 15.0
                elif diff > 15.0:
                    score -= 20.0
            if score > best_score:
                best_score = score
                best_c = c
        if not best_c:
            return None
        r2 = requests.get(
            "https://krcs.kugou.com/download",
            params={
                "ver": 1, "client": "pc", "id": best_c["id"],
                "accesskey": best_c["accesskey"], "fmt": "lrc", "charset": "utf8",
            },
            headers={"User-Agent": USER_AGENT},
            timeout=(3, 5),
        )
        if r2.status_code != 200:
            return None
        encoded = (r2.json() or {}).get("content") or ""
        if not encoded:
            return None
        raw_lrc = base64.b64decode(encoded).decode("utf-8", errors="ignore")
        c_dur = int(best_c.get("duration") or 0)
        lines, ws, _ = parse_lrc(raw_lrc, duration_ms=c_dur or duration_s * 1000)
        if len(lines) < 4:
            return None
        return LyricCandidate(
            source="kugou",
            synced=True,
            word_synced=ws,
            lines=lines,
            duration_ms=c_dur or duration_s * 1000,
            matched_title=best_c.get("song") or "",
            matched_artist=best_c.get("singer") or "",
        )
    except Exception:
        return None


def _fetch_youtube_captions(video_id: str, duration_s: int) -> LyricCandidate | None:
    """Fetch exact word/line-timed YouTube captions via Innertube timedtext (srv3/xml, ~0.6s)."""
    if not video_id or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        return None
    yt_headers = {"User-Agent": "com.google.android.youtube/20.10.38 (Linux; U; Android 14)"}
    try:
        r = requests.post(
            "https://www.youtube.com/youtubei/v1/player",
            json={
                "videoId": video_id,
                "context": {
                    "client": {
                        "clientName": "ANDROID",
                        "clientVersion": "20.10.38",
                        "hl": "en",
                        "gl": "US",
                    }
                },
            },
            headers=yt_headers,
            timeout=(2.5, 4),
        )
        if r.status_code != 200:
            return None
        tracks = (
            ((r.json() or {}).get("captions") or {})
            .get("playerCaptionsTracklistRenderer", {})
            .get("captionTracks")
            or []
        )
        if not tracks:
            return None

        # Prefer manual subtitles over ASR (kind == 'asr'), and English first
        def rank_track(t: dict) -> tuple[int, int]:
            is_asr = 1 if t.get("kind") == "asr" else 0
            lang = (t.get("languageCode") or "").lower()
            is_en = 0 if lang.startswith("en") else 1
            return (is_asr, is_en)

        chosen = min(tracks, key=rank_track)
        base_url = chosen.get("baseUrl") or ""
        if not base_url:
            return None
        is_manual = chosen.get("kind") != "asr"

        r2 = requests.get(base_url, headers=yt_headers, timeout=(2.5, 4))
        if r2.status_code != 200 or not r2.text.strip():
            return None
        root = ET.fromstring(r2.text)
        lines: list[LyricLine] = []
        any_word_ts = False

        # Format 3 (<timedtext format="3"><body><p t="..." d="..."><s>...</s></p></body>)
        for p in root.iter("p"):
            t_raw = p.attrib.get("t")
            if t_raw is None:
                continue
            t_start = int(t_raw)
            d_dur = int(p.attrib.get("d") or 3000)
            segs = list(p.iter("s"))
            if segs:
                parts: list[str] = []
                words: list[LyricWord] = []
                for idx, s_el in enumerate(segs):
                    tok = html.unescape("".join(s_el.itertext())).replace("\n", " ").strip()
                    if not tok or tok in {"♪", "♫"}:
                        continue
                    parts.append(tok)
                    off = s_el.attrib.get("t")
                    if off is not None or (idx == 0 and any(x.attrib.get("t") is not None for x in segs[1:])):
                        any_word_ts = True
                        ws = t_start + (int(off) if off is not None else 0)
                        nxt_off = None
                        for nxt in segs[idx + 1:]:
                            if nxt.attrib.get("t") is not None:
                                nxt_off = int(nxt.attrib["t"])
                                break
                        we = t_start + nxt_off if nxt_off is not None else t_start + d_dur
                        for sub in tok.split():
                            words.append(LyricWord(ws, max(we, ws + 80), sub))
                full = re.sub(r"\s+", " ", " ".join(parts)).strip()
            else:
                full = re.sub(r"\s+", " ", html.unescape("".join(p.itertext())).replace("\n", " ")).strip()
                words = []
            if not full or CAPTION_NOISE_RE.match(full):
                continue
            full = full.strip("♪♫ ").strip()
            if full:
                lines.append(LyricLine(t_start, t_start + d_dur, full, words if any_word_ts else []))

        # Fallback classic <transcript><text start="..." dur="...">
        if not lines:
            for el in root.iter("text"):
                st = el.attrib.get("start")
                if st is None:
                    continue
                t_start = int(round(float(st) * 1000))
                d_dur = int(round(float(el.attrib.get("dur") or 3.0) * 1000))
                full = re.sub(r"\s+", " ", html.unescape("".join(el.itertext())).replace("\n", " ")).strip()
                if not full or CAPTION_NOISE_RE.match(full):
                    continue
                full = full.strip("♪♫ ").strip()
                if full:
                    lines.append(LyricLine(t_start, t_start + d_dur, full))

        lines = finalize_lines(lines, duration_ms=duration_s * 1000)
        if len(lines) < 4:
            return None
        return LyricCandidate(
            source="youtube-subs" if is_manual else "youtube-captions",
            synced=True,
            word_synced=any_word_ts,
            lines=lines,
            duration_ms=duration_s * 1000,
            video_locked=True,
        )
    except Exception:
        return None


def _fetch_lyrics_ovh(title: str, artist: str, duration_s: int) -> LyricCandidate | None:
    """Last-resort unsynced plain lyrics fallback."""
    if not title or not artist:
        return None
    try:
        from urllib.parse import quote

        url = f"https://api.lyrics.ovh/v1/{quote(artist)}/{quote(title)}"
        r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=(2, 4))
        if r.status_code != 200:
            return None
        raw = (r.json() or {}).get("lyrics") or ""
        lines = parse_plain_lyrics(raw, duration_s * 1000)
        if not lines:
            return None
        return LyricCandidate(
            source="lyrics-ovh",
            synced=False,
            word_synced=False,
            lines=lines,
            duration_ms=duration_s * 1000,
            matched_title=title,
            matched_artist=artist,
        )
    except Exception:
        return None


# ── Cross-Source Alignment & Scoring Superpowers ─────────────────────────────

def _align_to_anchor(target: LyricCandidate, anchor: LyricCandidate) -> tuple[int, int]:
    """
    Estimate timeline shift (in ms) needed so `target` matches `anchor`
    (e.g., aligning word-by-word studio Apple/NetEase lyrics onto a YouTube
    music video that has a 14-second intro!).
    Returns (offset_ms, matched_count).
    """
    if not target.synced or not anchor.synced:
        return 0, 0
    a_norm = [(_norm(l.text), l.start_ms) for l in anchor.lines if len(_norm(l.text)) >= 8]
    t_norm = [(_norm(l.text), l.start_ms) for l in target.lines if len(_norm(l.text)) >= 8]
    if len(a_norm) < 3 or len(t_norm) < 3:
        return 0, 0

    deltas: list[int] = []
    # Match each target line to its best text match in anchor (avoiding chorus ambiguity by checking top similarity)
    for t_txt, t_ms in t_norm:
        t_words = set(t_txt.split())
        if len(t_words) < 3:
            continue
        matches: list[tuple[float, int]] = []
        for a_txt, a_ms in a_norm:
            a_words = set(a_txt.split())
            inter = len(t_words & a_words)
            if inter == 0:
                continue
            sim = (2.0 * inter) / (len(t_words) + len(a_words))
            if sim >= 0.72:
                matches.append((sim, a_ms - t_ms))
        # Only use lines that match unambiguously (or appear once) so repeated choruses don't skew alignment
        if len(matches) == 1:
            deltas.append(matches[0][1])

    if len(deltas) < 3:
        return 0, 0

    med = int(round(statistics.median(deltas)))
    inliers = [d for d in deltas if abs(d - med) <= 1200]
    if len(inliers) < 3 or (len(inliers) / len(deltas)) < 0.55:
        return 0, 0
    refined = int(round(statistics.median(inliers)))
    if abs(refined) > 65_000:
        return 0, 0
    return refined, len(inliers)


def _shift_lines(lines: list[LyricLine], delta_ms: int) -> list[LyricLine]:
    if delta_ms == 0:
        return lines
    shifted: list[LyricLine] = []
    for l in lines:
        s = max(0, l.start_ms + delta_ms)
        e = max(s + 100, l.end_ms + delta_ms)
        words = [
            LyricWord(max(0, w.start_ms + delta_ms), max(w.start_ms + delta_ms + 50, w.end_ms + delta_ms), w.text)
            for w in l.words
        ]
        shifted.append(LyricLine(s, e, l.text, words))
    return shifted


def _score_candidate(cand: LyricCandidate, duration_s: int) -> float:
    score = 0.0
    if cand.word_synced:
        score += 55.0
    elif cand.synced:
        score += 30.0
    else:
        score += 5.0

    # Source fidelity preference: studio/label-timed sources outrank community-tapped LRCLIB
    # (which is frequently 400-850ms late due to human tapping reaction time).
    source_bonus = {
        "local-lrc": 45.0,
        "embedded-sylt": 40.0,
        "embedded-lrc": 40.0,
        "betterlyrics": 28.0,
        "binimum": 26.0,
        "netease-yrc": 24.0,
        "netease-lrc": 19.0,
        "ytmusic": 17.0,
        "lrclib": 11.0,
        "kugou": 8.0,
        "youtube-subs": 6.0,
        "youtube-captions": -42.0,
    }
    score += source_bonus.get(cand.source.split("+", 1)[0], 0.0)

    if cand.video_locked and cand.synced:
        score += 22.0

    if duration_s > 0 and cand.duration_ms > 0 and not cand.video_locked:
        diff = abs(cand.duration_ms / 1000.0 - duration_s)
        if diff <= 1.5:
            score += 32.0
        elif diff <= 3.5:
            score += 20.0
        elif diff <= 7.0:
            score += 8.0
        elif diff > 15.0:
            score -= 28.0

    if len(cand.lines) < 4:
        score -= 30.0
    return score


# ── Caching & Offset Persistence ─────────────────────────────────────────────

def track_lyrics_key(track: dict, title: str = "", artist: str = "") -> str:
    vid = track.get("offline_id") or track.get("id") or ""
    if vid and re.fullmatch(r"[A-Za-z0-9_-]{11}", str(vid)):
        return f"yt-{vid}"
    basis = f"{_norm(artist)}|{_norm(title)}|{track.get('local_path') or ''}"
    digest = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
    return f"trk-{digest}"


def lyrics_cache_path(key: str) -> Path:
    LYRICS_CACHE.mkdir(parents=True, exist_ok=True)
    return LYRICS_CACHE / f"{key}.json"


def load_track_offset(key: str) -> int:
    offsets = load_json(OFFSETS_FILE, {})
    if isinstance(offsets, dict):
        try:
            return int(offsets.get(key, 0))
        except (TypeError, ValueError):
            return 0
    return 0


def save_track_offset(key: str, offset_ms: int) -> None:
    offsets = load_json(OFFSETS_FILE, {})
    if not isinstance(offsets, dict):
        offsets = {}
    offsets[key] = int(max(-30_000, min(30_000, offset_ms)))
    save_json(OFFSETS_FILE, offsets)


def nudge_cached_offset(cache_file: str | Path, delta_ms: int) -> dict | None:
    """Adjust offset_ms in both offsets.json and the track's cached JSON file."""
    path = Path(cache_file)
    data = load_json(path, None)
    if not isinstance(data, dict):
        return None
    key = data.get("track_key") or path.stem
    new_offset = int(max(-30_000, min(30_000, int(data.get("offset_ms", 0)) + delta_ms)))
    data["offset_ms"] = new_offset
    save_track_offset(key, new_offset)
    save_json(path, data)
    return data


# ── Main Fetch Orchestrator ──────────────────────────────────────────────────

def fetch_lyrics(
    track: dict,
    *,
    title: str = "",
    artist: str = "",
    album: str = "",
    duration_s: float = 0.0,
    force: bool = False,
) -> tuple[str, dict | None]:
    """
    Fetch, score, align, and cache synchronized lyrics for a track.
    Returns `(cache_file_path_str, payload_dict)` (or `("", None)` if unavailable).
    """
    raw_title = title or track.get("title") or ""
    raw_artist = artist or track.get("author") or ""
    raw_album = album or track.get("album") or ""
    dur_s = int(round(duration_s or track.get("duration") or 0))
    dur_ms = dur_s * 1000
    video_id = track.get("offline_id") or track.get("id") or ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", str(video_id)):
        video_id = ""

    clean_title, clean_artist = clean_metadata(raw_title, raw_artist)
    if not clean_title:
        return "", None

    key = track_lyrics_key(track, clean_title, clean_artist)
    cache_path = lyrics_cache_path(key)

    # 1. Fast disk cache hit
    if not force and cache_path.is_file():
        cached = load_json(cache_path, None)
        if isinstance(cached, dict) and cached.get("version") == SCHEMA_VERSION:
            age = time.time() - float(cached.get("fetched_at", 0))
            if cached.get("lines"):
                # Keep synced hits permanently; retry unsynced fallbacks after 10 min in case of transient timeout
                if cached.get("synced") or age < 600:
                    saved_off = load_track_offset(key)
                    if saved_off and cached.get("offset_ms", 0) != saved_off:
                        cached["offset_ms"] = saved_off
                        save_json(cache_path, cached)
                    return str(cache_path), cached
            elif age < CACHE_TTL_NEGATIVE:
                return "", None

    # 2. Local sidecar / embedded tags (instant, offline)
    local_cand = _fetch_local(track, dur_ms)
    if local_cand and local_cand.synced:
        payload = _build_payload(key, clean_title, clean_artist, local_cand, dur_ms)
        save_json(cache_path, payload)
        return str(cache_path), payload

    # 3. Query online synced providers in parallel
    candidates: list[LyricCandidate] = []
    if local_cand:
        candidates.append(local_cand)

    pool = ThreadPoolExecutor(max_workers=6)
    try:
        futures = {
            pool.submit(_fetch_betterlyrics, clean_title, clean_artist, dur_s): "betterlyrics",
            pool.submit(_fetch_binimum, clean_title, clean_artist, dur_s): "binimum",
            pool.submit(_fetch_netease, clean_title, clean_artist, dur_s): "netease",
            pool.submit(_fetch_lrclib, clean_title, clean_artist, dur_s, raw_album): "lrclib",
            pool.submit(_fetch_kugou, clean_title, clean_artist, dur_s): "kugou",
        }
        if video_id:
            futures[pool.submit(_fetch_ytmusic, video_id, dur_s)] = "ytmusic"

        completed = 0
        try:
            for fut in as_completed(futures, timeout=8.0):
                completed += 1
                try:
                    res = fut.result()
                    if res and res.lines:
                        candidates.append(res)
                except Exception:
                    pass
                # Fast-path exit: once we have a duration-matched word-synced studio hit
                # and at least 2 providers answered, return immediately (~1-2s).
                if completed >= 2 and any(
                    c.word_synced
                    and (dur_s <= 0 or c.duration_ms <= 0 or abs(c.duration_ms / 1000.0 - dur_s) <= 2.5)
                    for c in candidates
                ):
                    break
        except TimeoutError:
            # Harvest whatever finished before the deadline without waiting on stragglers.
            for fut in futures:
                if fut.done() and not fut.cancelled():
                    try:
                        res = fut.result()
                        if res and res.lines:
                            candidates.append(res)
                    except Exception:
                        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    # 4. Determine whether we need YouTube Captions (either as fallback OR as video timeline anchor)
    best_synced = [c for c in candidates if c.synced]
    yt_anchor = next((c for c in best_synced if c.video_locked), None)

    need_yt_captions = False
    if video_id:
        if not best_synced:
            need_yt_captions = True
        elif yt_anchor is None and dur_s > 0:
            # If the top studio candidate's duration differs from the playing YouTube video by >1.8s,
            # pull YT captions as an alignment anchor (e.g. music video intro offset!).
            top_pre = max(best_synced, key=lambda c: _score_candidate(c, dur_s))
            if top_pre.duration_ms > 0 and abs(top_pre.duration_ms / 1000.0 - dur_s) > 1.8:
                need_yt_captions = True

    if need_yt_captions:
        yt_caps = _fetch_youtube_captions(video_id, dur_s)
        if yt_caps and yt_caps.lines:
            candidates.append(yt_caps)
            if yt_anchor is None:
                yt_anchor = yt_caps

    # 5. Last-resort plain fallback if nothing at all came back
    if not candidates:
        ovh = _fetch_lyrics_ovh(clean_title, clean_artist, dur_s)
        if ovh and ovh.lines:
            candidates.append(ovh)

    if not candidates:
        # Write lightweight negative cache entry
        save_json(cache_path, {
            "version": SCHEMA_VERSION,
            "track_key": key,
            "title": clean_title,
            "artist": clean_artist,
            "source": "none",
            "synced": False,
            "word_synced": False,
            "offset_ms": 0,
            "fetched_at": int(time.time()),
            "lines": [],
        })
        return "", None

    # 6. Cross-source timeline alignment superpower!
    # If we have a video-locked anchor (YTMusic TimedLyrics or YouTube Captions) AND
    # a higher-resolution word/studio candidate, align the studio candidate onto the video timeline!
    if yt_anchor is not None:
        for cand in candidates:
            if cand is yt_anchor or cand.video_locked or not cand.synced:
                continue
            delta_ms, matches = _align_to_anchor(cand, yt_anchor)
            if matches >= 3:
                if abs(delta_ms) >= 180:
                    cand.lines = _shift_lines(cand.lines, delta_ms)
                    cand.source = f"{cand.source}+aligned({delta_ms:+d}ms)"
                # Mark as timeline-verified against the exact YouTube video!
                cand.video_locked = True
                cand.duration_ms = dur_ms or cand.duration_ms

    winner = max(candidates, key=lambda c: _score_candidate(c, dur_s))

    payload = _build_payload(key, clean_title, clean_artist, winner, dur_ms)
    save_json(cache_path, payload)
    return str(cache_path), payload


def _build_payload(
    key: str,
    title: str,
    artist: str,
    cand: LyricCandidate,
    duration_ms: int,
) -> dict[str, Any]:
    saved_offset = load_track_offset(key)
    return {
        "version": SCHEMA_VERSION,
        "track_key": key,
        "title": title,
        "artist": artist,
        "source": cand.source,
        "synced": cand.synced,
        "word_synced": cand.word_synced,
        "offset_ms": saved_offset,
        "duration_ms": duration_ms or cand.duration_ms,
        "fetched_at": int(time.time()),
        "lines": [l.to_dict() for l in cand.lines],
    }


def active_line_at(payload: dict | None, pos_ms: int) -> tuple[str, str]:
    """Return `(current_line_text, next_line_text)` for terminal display helpers."""
    if not payload or not payload.get("lines"):
        return "", ""
    t = pos_ms + int(payload.get("offset_ms") or 0)
    lines = payload["lines"]
    active_idx = -1
    for idx, line in enumerate(lines):
        if line["start_ms"] <= t:
            active_idx = idx
        else:
            break
    if active_idx < 0:
        return "", lines[0]["text"] if lines else ""
    cur = lines[active_idx]
    nxt = lines[active_idx + 1]["text"] if active_idx + 1 < len(lines) else ""
    if t > cur["end_ms"] + 2500:
        return "♪", nxt
    return cur["text"], nxt
