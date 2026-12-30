import io
import re
import urllib.request
from pathlib import Path
from PIL import Image, ImageEnhance, ImageOps
from rich.style import Style
from rich.text import Text

from sawstream.storage import THUMB_CACHE

HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) SawStream/2.5"}
MAX_THUMBNAIL_SIZE = 2 * 1024 * 1024


def idle_artwork() -> Text:
    """A 22 × 18 pixel sunset sleeve for tracks without embedded artwork."""
    palette = {
        ".": "#161529", ":": "#39274b", "-": "#74385a", "+": "#b44761",
        "o": "#ed674f", "x": "#ffac58", "@": "#ffe190", "*": "#fff5cd",
        "w": "#38716e", "g": "#183739", "k": "#0a191f",
    }
    sky = (
        "......................",
        "....@.....::......x...",
        "::.....:::::::::::::::",
        ":::::::-:---:::---::::",
        "--::---@@@@@@---------",
        "------@******@-----::-",
        "+++++@********@+++++++",
        "-++++@@@@@@@@@@+++---+",
        "gg+oooxxxxxxxxoooogggo",
        "gggggo@@@@@@@@oogggggg",
        "kkgggggo@@@@oogggggkkk",
        "kkkkggggoxxxoggggkkkkk",
        "kkkkkkwww@@@wwwwkkkkkk",
        "gggwwwww@xx@@wwwwwwggg",
        "kgwwwggwwoxxwwwggwwgkk",
        "kkgggwwwxx@oxwwwwwggkk",
        "kkkkgggwwwxxwwwgggkkkk",
        "kkkkkkkkggwwwggkkkkkkk",
    )
    out = Text(no_wrap=True)
    for y in range(0, len(sky), 2):
        if y:
            out.append("\n")
        for top, bottom in zip(sky[y], sky[y + 1]):
            out.append("▀", f"{palette[top]} on {palette[bottom]}")
    return out


def mini_idle_artwork() -> Text:
    lines = ("    ▄████▄    ", "  ▄██▀▀▀▀██▄  ", " ██▀ ▄██▄ ▀██ ",
             " ██ ▐█  █▌ ██ ", " ██▄ ▀██▀ ▄██ ", "  ▀██▄▄▄▄██▀  ", "    ▀████▀    ")
    return Text("\n".join(lines), style="#d0f64b on #152a28")


def _load_thumb_bytes(url: str, vid_id: str = "") -> bytes | None:
    cache_path = THUMB_CACHE / f"{vid_id}.jpg" if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", vid_id or "") else None
    raw = None

    if cache_path and cache_path.exists():
        try:
            with cache_path.open("rb") as file:
                raw = file.read(MAX_THUMBNAIL_SIZE + 1)
        except OSError:
            raw = None

    if raw is None and (url or "").startswith(("https://", "http://")):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=3) as resp:
                raw = resp.read(MAX_THUMBNAIL_SIZE + 1)
            if cache_path and raw and len(raw) <= MAX_THUMBNAIL_SIZE:
                try:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    cache_path.write_bytes(raw)
                except OSError:
                    pass
        except Exception:
            raw = None
    return raw if raw and len(raw) <= MAX_THUMBNAIL_SIZE else None


def _img_to_halfblocks(img: Image.Image, cols: int, rows: int) -> Text:
    img = ImageEnhance.Contrast(img).enhance(1.10)
    img = ImageEnhance.Color(img).enhance(1.15)
    img = ImageEnhance.Sharpness(img).enhance(1.20)
    img = img.resize((cols, rows * 2), Image.Resampling.LANCZOS)
    pixels = img.load()
    out = Text()
    for y in range(0, rows * 2, 2):
        for x in range(cols):
            r1, g1, b1 = pixels[x, y]
            r2, g2, b2 = pixels[x, y + 1]
            out.append(
                "▀",
                style=Style(
                    color=f"rgb({r1},{g1},{b1})",
                    bgcolor=f"rgb({r2},{g2},{b2})",
                ),
            )
        if y < rows * 2 - 2:
            out.append("\n")
    return out


def render_covers(url: str, vid_id: str = "", local_art: str | None = None) -> tuple[Text, Text]:
    """Build both cover sizes after a single download and decode."""
    raw = None
    if local_art:
        try:
            with Path(local_art).open("rb") as file:
                raw = file.read(MAX_THUMBNAIL_SIZE + 1)
                if len(raw) > MAX_THUMBNAIL_SIZE:
                    raw = None
        except OSError:
            pass
    raw = raw or _load_thumb_bytes(url, vid_id)
    if raw:
        try:
            img = Image.open(io.BytesIO(raw)).convert("RGB")
            if img.size == (480, 360):
                img = img.crop((0, 45, 480, 315))
            width, height = img.size
            side = min(width, height)
            left, top = (width - side) // 2, (height - side) // 2
            square = img.crop((left, top, left + side, top + side))
            return _img_to_halfblocks(ImageOps.fit(img, (44, 36)), 22, 9), _img_to_halfblocks(square, 14, 7)
        except (ValueError, OSError):
            pass
    return idle_artwork(), mini_idle_artwork()
