"""Cached ASCII playback for the home panel. No executable animation files."""

from functools import lru_cache
from itertools import groupby
from pathlib import Path
from time import monotonic
from zipfile import ZipFile

from PIL import Image, ImageOps
from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual import work
from textual.geometry import Region
from textual.strip import Strip
from textual.widget import Widget

from sawstream.storage import CONFIG_DIR

# The supplied 18 × 50 ms loop has three interpolated samples per source frame.
FPS = 60
COUNT = 54
SIZES = ((26, 5), (28, 5), (32, 6), (34, 6), (38, 7), (40, 7),
         (44, 8), (46, 8), (50, 9), (52, 9), (56, 10))
BACKGROUND = "#080b0e"
BLANK = Style(bgcolor=BACKGROUND)


@lru_cache(maxsize=2)
def _bank(width, height):
    # Each archive entry contains a single resolution, packed as glyph/R/G/B.
    with ZipFile(Path(__file__).with_name("nahieee.zip")) as archive:
        data = archive.read(str(width))
    if len(data) != width * height * COUNT * 4:
        raise ValueError("Invalid home animation size")
    return data


@lru_cache(maxsize=2048)
def _ink(rgb):
    return Style(color=Color.from_rgb(*rgb), bgcolor=BACKGROUND)


@lru_cache(maxsize=COUNT * 2)
def _frame(width, height, index):
    """Build a frame once, including its terminal colors, grouping adjacent runs."""
    data = _bank(width, height)
    start = index * width * height * 4
    lines = []
    for y in range(height):
        offset = start + y * width * 4
        offsets = range(offset, offset + width * 4, 4)
        runs = groupby(offsets, key=lambda i: data[i + 1:i + 4])
        segments = [Segment(bytes(data[i] for i in cells).decode("ascii"), _ink(rgb))
                    for rgb, cells in runs]
        lines.append(Strip(segments, width))
    return tuple(lines)


def _gif(path, width, height):
    """Decode an optional local override outside the UI loop."""
    ramp = " .:-=+*#%@"
    ink = Style(color="#d0f64b", bgcolor=BACKGROUND)
    frames = []
    try:
        if path.stat().st_size > 12_000_000:
            return ()
        with Image.open(path, formats=["GIF"]) as image:
            if image.width * image.height > 2_000_000:
                return ()
            for i in range(80):
                try:
                    image.seek(i)
                except EOFError:
                    break
                small = ImageOps.fit(image.convert("L"), (width, 2 * height))
                gray = small.resize((width, height)).tobytes()
                lines = []
                for offset in range(0, len(gray), width):
                    text = "".join(ramp[p * len(ramp) // 256] for p in gray[offset:offset + width])
                    lines.append(Strip([Segment(text, ink)], width))
                duration = max(1, min(FPS, round(image.info.get("duration", 100) * FPS / 1000)))
                frames.extend([tuple(lines)] * duration)
    except (OSError, ValueError, SyntaxError, EOFError, IndexError, Image.DecompressionBombError):
        return ()
    return tuple(frames)


@lru_cache(maxsize=COUNT * 2)
def _prepared(grid, index, width, height):
    return _center(_frame(*grid, index), width, height)


def _center(lines, width, height):
    left = (width - lines[0].cell_length) // 2
    right = width - left - lines[0].cell_length
    top = (height - len(lines)) // 2
    rows = [Strip.blank(width, BLANK)] * height
    for y, line in enumerate(lines, top):
        rows[y] = Strip.join((Strip.blank(left, BLANK), line, Strip.blank(right, BLANK)))
    return tuple(rows)


class HomeAnimation(Widget):
    """Only repaint this rectangle. Skip stale frames instead of queuing them."""

    def __init__(self):
        super().__init__(id="home-animation")
        self._clock = None
        self._started = monotonic()
        self.index = 0
        self._override = ()
        self._grid = None

    def on_mount(self):
        if not self.app.is_headless:
            self._clock = self.set_interval(1 / FPS, self.advance, pause=True)

    def on_show(self):
        if self._clock:
            self._clock.resume()

    def on_hide(self):
        if self._clock:
            self._clock.pause()

    def on_resize(self):
        width, height = self.size
        grid = next(((w, h) for w, h in reversed(SIZES) if w <= width and h <= height), None)
        if grid != self._grid:
            self._grid = grid
            self._override = ()
            self.index = 0
            if grid and (CONFIG_DIR / "home.gif").is_file():
                self._load_gif(grid)

    @work(exclusive=True)
    async def _load_gif(self, grid):
        import asyncio
        frames = await asyncio.to_thread(_gif, CONFIG_DIR / "home.gif", *grid)
        if grid == self._grid and frames:
            self._override = frames
            self.index = 0
            self.refresh()

    def advance(self):
        if self._grid is None or not self.screen.is_active:
            return
        index = int((monotonic() - self._started) * FPS) % (len(self._override) or COUNT)
        if index != self.index:
            self.index = index
            self.refresh()

    def render_lines(self, crop: Region) -> list[Strip]:
        # A borderless fixed area can reuse the prepared strips without a full
        # Rich layout or a second style pass. Respect Textual's partial redraws.
        width, height = self.size
        if not self._grid or width < self._grid[0] or height < self._grid[1]:
            return [Strip.blank(crop.width, BLANK)] * crop.height
        if self._override:
            rows = _center(self._override[self.index], width, height)
        else:
            rows = _prepared(self._grid, self.index, width, height)
        return [row.crop(crop.x, crop.right) for row in rows[crop.y:crop.bottom]]
