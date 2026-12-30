"""Aspect-correct home GIF. Native Kitty playback and a portable text renderer."""

import asyncio
from bisect import bisect_right
from functools import lru_cache
from pathlib import Path
from secrets import randbelow
from time import monotonic

from PIL import Image
from rich.segment import Segment
from rich.style import Style
from textual import work
from textual.geometry import Region
from textual.strip import Strip
from textual.widget import Widget

from sawstream import kitty
from sawstream.storage import CONFIG_DIR

SOURCE = Path(__file__).with_name("home.gif")
SIZE = (1032, 367)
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
    with Image.open(path, formats=["GIF"]) as image:
        if path.stat().st_size > 12_000_000 or image.width * image.height > 2_000_000:
            raise ValueError("Home GIF exceeds size limits")
        for i in range(80):
            try:
                image.seek(i)
            except EOFError:
                break
            yield image, min(10000, max(16, image.info.get("duration", 100)))


@lru_cache(maxsize=32)
def _ink(level):
    return Style(color=f"#{level:02x}{level:02x}{level:02x}", bgcolor="#080b0e")


def _braille(frame, width, height):
    # Eight independent dots per cell. Compensate for thin strokes in the
    # source being averaged with the dark background during downsampling.
    sample = frame.convert("L").resize((width * 2, height * 4), Image.Resampling.LANCZOS)
    pixels = sample.tobytes()
    stride = width * 2
    offsets = [(i // 2) * stride + i % 2 for i in range(8)]
    rows = []
    for y in range(height):
        segments = []
        for x in range(width):
            start = y * 4 * stride + x * 2
            values = [pixels[start + offset] for offset in offsets]
            peak = max(values)
            cutoff = max(15, peak * .54)
            bits = sum(dot for dot, value in zip(DOTS, values) if value >= cutoff)
            level = min(255, max(0, peak - 9) * 4 + 48) | 7
            segments.append(Segment(chr(0x2800 + bits) if bits else " ", _ink(level) if bits else BLANK))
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
        self._native = False
        self._image_id = randbelow(0xffff00) + 256
        self._uploaded = False
        self._placed = None
        self._shown = False
        self._clock = None
        self._grid = None
        self._frames = []
        self._ends = []
        self.index = 0
        self._started = monotonic()

    def on_mount(self):
        if self.app.is_headless:
            return
        self._native = bool(kitty.supported() and self.app.console.color_system == "truecolor"
                            and not (CONFIG_DIR / "home.gif").is_file())
        if self._native:
            self._upload()
        else:
            self._clock = self.set_interval(1 / 60, self.advance, pause=True)

    def _send(self, options):
        if self.app._driver:
            self.app._driver.write(kitty.command(self._image_id, options))

    @work
    async def _upload(self):
        # Keep both GIF decoding and compression off the input/playback loop.
        def packets():
            for i, (frame, duration) in enumerate(_frames(SOURCE)):
                yield kitty.upload(self._image_id, frame, i == 0, duration)

        data = packets()
        count = 0
        while packet := await asyncio.to_thread(next, data, None):
            self.app._driver.write(packet)
            count += 1
            if count == 3 and self._shown:
                self._send("a=a,s=2")
            if not self._uploaded:
                self._uploaded = True
                self._place()
        if self._shown:
            self._send("a=a,s=3,v=1")

    def _place(self):
        if not self._uploaded or not self._grid or self._placed == self._grid:
            return
        width, height = self._grid
        if self._placed:
            self._send("a=d,d=i")
        self._send(f"a=p,U=1,c={width},r={height}")
        self._placed = self._grid
        self._frames = [kitty.placeholders(self._image_id, width, height)]
        self.refresh()

    def on_show(self):
        self._shown = True
        if self._uploaded:
            self._send("a=a,s=3,v=1")
        if self._clock and self._ends:
            self._clock.resume()

    def on_hide(self):
        self._shown = False
        if self._uploaded:
            self._send("a=a,s=1")
        if self._clock:
            self._clock.pause()

    def on_unmount(self):
        if self._uploaded:
            self._send("a=d,d=I")

    def on_resize(self):
        width, height = self.size
        # Textual can report a one-column intermediate size while the
        # surrounding layout switches between compact and full headers.
        if width < 8 or not height:
            return
        grid = fit(width, min(height, len(kitty.ROWS)), SIZE, cell_aspect())
        if grid == self._grid:
            return
        self._grid = grid
        if self._native:
            self._place()
        elif self._clock:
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
        elapsed = (monotonic() - self._started) * 1000 % self._ends[-1]
        index = bisect_right(self._ends, elapsed)
        if index != self.index:
            self.index = index
            self.refresh()

    def render_lines(self, crop: Region) -> list[Strip]:
        width, height = self.size
        lines = self._frames[self.index] if self._frames else ()
        if not lines or width < lines[0].cell_length or height < len(lines):
            return [Strip.blank(crop.width, BLANK)] * crop.height
        rows = _center(lines, width, height)
        return [row.crop(crop.x, crop.right) for row in rows[crop.y:crop.bottom]]
