"""Portable Unicode animation. Each character carries a 2 by 4 dot pattern."""

import asyncio
from bisect import bisect_right
from functools import lru_cache
from pathlib import Path
import zlib
from time import monotonic

from PIL import Image, ImageChops
from rich.segment import Segment
from rich.style import Style
from textual import work
from textual.geometry import Region
from textual.strip import Strip
from textual.widget import Widget

from sawstream.pulse import Pulse
from sawstream.storage import CONFIG_DIR

SOURCE = Path(__file__).with_name("animation.dat")
SIZE = (220, 78)
BLANK = Style(bgcolor="#080b0e")
DOTS = (1, 8, 2, 16, 4, 32, 64, 128)


def cell_aspect():
    """Pixel height/width of a terminal cell, with a portable 1:2 default."""
    try:
        import fcntl
        import struct
        import termios
        rows, cols, width, height = struct.unpack("HHHH", fcntl.ioctl(1, termios.TIOCGWINSZ, bytes(8)))
        aspect = height * cols / (rows * width)
        if 1 <= aspect <= 4:
            return aspect
    except (ImportError, OSError, ZeroDivisionError, AttributeError):
        pass
    return 2.0


def fit(width, height, size, aspect):
    ratio = size[0] * aspect / size[1]
    return max(1, min(width, round(height * ratio))), max(1, min(height, round(width / ratio)))


def _frames(path):
    if path == SOURCE:
        # Original packed RGB deltas from nahieee_ascii.py, never executable.
        data = zlib.decompress(path.read_bytes())
        size = SIZE[0] * SIZE[1] * 3
        previous = Image.new("RGB", SIZE)
        frames = []
        for i in range(18):
            delta = Image.frombytes("RGB", SIZE, data[i * size:(i + 1) * size])
            previous = ImageChops.add_modulo(previous, delta)
            frames.append(previous)
        for i, frame in enumerate(frames):
            yield frame, 17
            yield Image.blend(frame, frames[(i + 1) % 18], 1 / 3), 16
            yield Image.blend(frame, frames[(i + 1) % 18], 2 / 3), 17
        return
    with Image.open(path, formats=["GIF"]) as image:
        if path.stat().st_size > 12_000_000 or image.width * image.height > 2_000_000:
            raise ValueError("Home GIF exceeds size limits")
        for i in range(80):
            try:
                image.seek(i)
            except EOFError:
                break
            yield image, min(10000, max(16, image.info.get("duration", 100)))


@lru_cache(maxsize=128)
def _ink(level, accent):
    if accent:
        return Style(color=f"#{level:02x}{int(level*.42):02x}{int(level*.25):02x}", bgcolor="#080b0e")
    return Style(color=f"#{level:02x}{level:02x}{level:02x}", bgcolor="#080b0e")


def _braille(frame, width, height):
    rgb = frame.convert("RGB")
    sample = rgb.convert("L").resize((width * 2, height * 4), Image.Resampling.LANCZOS)
    pixels = sample.tobytes()
    red, _, blue = rgb.split()
    mask = ImageChops.subtract(red, blue).resize((14, 6), Image.Resampling.BOX)
    warm = mask.resize((width, height)).tobytes()
    stride = width * 2
    offsets = [(i // 2) * stride + i % 2 for i in range(8)]
    rows = []
    # Ordered thresholds retain texture in solids and contours on dark edges.
    thresholds = (24, 144, 192, 72, 112, 208, 168, 48)
    for y in range(height):
        segments = []
        for x in range(width):
            start = y * 4 * stride + x * 2
            values = [pixels[start + offset] for offset in offsets]
            peak = max(values)
            bits = sum(dot for dot, value, cutoff in zip(DOTS, values, thresholds) if value >= cutoff)
            level = min(255, peak + 32) | 15
            style = _ink(level, warm[y * width + x] >= 12) if bits else BLANK
            segments.append(Segment(chr(0x2800 + bits) if bits else " ", style))
        rows.append(Strip(segments, width))
    return tuple(rows)


def _center(lines, width, height):
    pad = width - lines[0].cell_length
    left, right = Strip.blank(pad // 2, BLANK), Strip.blank(pad - pad // 2, BLANK)
    rows = [Strip.blank(width, BLANK)] * height
    for y, line in enumerate(lines, (height - len(lines)) // 2):
        rows[y] = Strip.join((left, line, right))
    return tuple(rows)


class HomeAnimation(Widget):
    def __init__(self):
        super().__init__(id="home-animation")
        self._shown = False
        self._clock = None
        self._grid = None
        self._frames = []
        self._ends = []
        self.index = 0
        self._started = monotonic()
        self._pulse = Pulse()
        self._burst = False

    def on_mount(self):
        if self.app.is_headless:
            return
        self._clock = self.set_interval(1 / 60, self.advance, pause=True)

    def on_show(self):
        self._shown = True
        if self._clock and self._ends:
            self._clock.resume()

    def on_hide(self):
        self._shown = False

        if self._clock:
            self._clock.pause()

    def on_resize(self):
        width, height = self.size
        # Textual can report a one-column intermediate size while the
        # surrounding layout switches between compact and full headers.
        if width < 8 or not height:
            return
        grid = fit(width, min(height, 40), SIZE, cell_aspect())
        if grid == self._grid:
            return
        self._grid = grid
        if self._clock:
            self._clock.pause()
            self._ends = []
            self._decode(grid, cell_aspect())

    @work(exclusive=True, group="resize")
    async def _decode(self, grid, aspect):
        await asyncio.sleep(.07)
        for path in (CONFIG_DIR / "home.gif", SOURCE):
            if not path.is_file():
                continue
            def frames():
                for frame, duration in _frames(path):
                    yield _braille(frame, *fit(*grid, frame.size, aspect)), duration

            data = frames()
            try:
                total = 0
                frames_out, ends = [], []
                while pair := await asyncio.to_thread(next, data, None):
                    frame, duration = pair
                    total += duration
                    frames_out.append(frame)
                    ends.append(total)
                    if len(ends) == 1:
                        self.index = 0
                        self._frames = [frame]
                        self.refresh()
                if ends:
                    self._frames, self._ends = frames_out, ends
                    self._started = monotonic()
                    if self._shown and len(ends) > 1:
                        self._clock.resume()
                    return
            except (OSError, ValueError, SyntaxError, EOFError, IndexError, Image.DecompressionBombError):
                continue

    def advance(self):
        if not self._shown or not self._ends or not self.screen.is_active:
            return
        elapsed = monotonic() - self._started
        state = self.app.mpv.snapshot_state() if getattr(self.app, "queue", None) else {}
        burst = False
        if state.get("phase") == "playing":
            elapsed, burst = self._pulse.sample(state)
        elapsed = elapsed * 1000 % self._ends[-1]
        index = bisect_right(self._ends, elapsed)
        if index != self.index or self._burst != burst:
            self._burst = burst
            self.index = index
            self.refresh()

    def render_lines(self, crop: Region) -> list[Strip]:
        width, height = self.size
        lines = self._frames[self.index] if self._frames else ()
        if not lines or width < lines[0].cell_length or height < len(lines):
            return [Strip.blank(crop.width, BLANK)] * crop.height
        if self._burst and self._ends:
            # Sweep a wide band over the subject without changing glyphs.
            w = lines[0].cell_length
            start = int((w * .48) * (self.index / len(self._ends)))
            end = start + max(1, w // 2)
            lines = tuple(Strip.join((line.crop(0, start),
                          Strip([Segment(line.text[start:end], _ink(255, True))], end - start),
                          line.crop(end, w))) for line in lines)
        rows = _center(lines, width, height)
        return [row.crop(crop.x, crop.right) for row in rows[crop.y:crop.bottom]]
