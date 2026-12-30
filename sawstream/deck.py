"""Terminal-native typography, halftone world map, player meters and key hints."""

from rich.cells import cell_len
from rich.text import Text
from textual import events
from textual.message import Message
from textual.widgets import Static

from sawstream.land import LAND, WIDTH

LIME = "#d0f64b"
WHITE = "#f4f6ed"
GOLD = "#ffc26a"
MUTED = "#94a1ac"
AQUA = "#62dfbc"

# Paired half blocks keep each pixel approximately square on a terminal grid.
# Each character carries its own advance width, including the wide w and m.
_TYPE = {
    "S": (7, (62, 127, 99, 96, 126, 63, 3, 99, 127, 62)),
    "a": (6, (0, 0, 0, 30, 63, 3, 31, 51, 63, 31)),
    "w": (9, (0, 0, 0, 387, 387, 411, 443, 511, 238, 198)),
    "t": (5, (0, 12, 12, 31, 31, 12, 12, 12, 15, 7)),
    "r": (5, (0, 0, 0, 27, 31, 28, 24, 24, 24, 24)),
    "e": (6, (0, 0, 0, 30, 63, 51, 63, 48, 63, 30)),
    "m": (9, (0, 0, 0, 494, 511, 411, 411, 411, 411, 411)),
}
_SMALL = {
    "S": (5, (15, 24, 24, 14, 3, 3, 30, 0)),
    "a": (5, (0, 0, 14, 3, 15, 27, 15, 0)),
    "w": (7, (0, 0, 99, 99, 107, 127, 54, 0)),
    "t": (4, (0, 6, 15, 6, 6, 6, 3, 0)),
    "r": (4, (0, 0, 13, 15, 12, 12, 12, 0)),
    "e": (5, (0, 0, 14, 27, 31, 24, 15, 0)),
    "m": (7, (0, 0, 126, 127, 107, 107, 107, 0)),
}


def banner(width: int) -> Text:
    """A two-ink wordmark that never wraps halfway through a glyph."""
    name = "SawStream"
    for font in (_TYPE, _SMALL):
        if sum(font[c][0] + 1 for c in name) - 1 <= width:
            break
    else:
        return Text.assemble(("Saw", f"bold {WHITE}"), ("Stream", f"bold {LIME}"))
    logo = Text(no_wrap=True)
    for y in range(0, len(font["S"][1]), 2):
        if y:
            logo.append("\n")
        for i, c in enumerate(name):
            if i:
                logo.append(" ")
            bits, rows = font[c]
            line = "".join(" ▀▄█"[((rows[y] >> x) & 1) + 2 * ((rows[y + 1] >> x) & 1)]
                           for x in reversed(range(bits)))
            logo.append(line, WHITE if i < 3 else LIME)
    return logo


def world(width: int, height: int) -> Text:
    """Sample the bundled land mask into a 2 × 4 braille grid per cell."""
    dots = ((1, 8), (2, 16), (4, 32), (64, 128))
    colors = ("#354841", "#526f50", "#719456", "#97b95b", "#b6d85f")
    out = Text(no_wrap=True)
    # A few illuminated points in the printed map, independent of mirror health.
    lights = {(int(width * x), int(height * y)) for x, y in
              ((.162, .33), (.373, .756), (.5, .24), (.72, .54), (.883, .35), (.92, .82))}
    for row in range(height):
        if row:
            out.append("\n")
        for col in range(width):
            mask = 0
            for j, pair in enumerate(dots):
                y = int((row + (j + .5) / 4) / height * len(LAND))
                for i, bit in enumerate(pair):
                    x = int((col + (i + .5) / 2) / width * WIDTH)
                    if LAND[y] & (1 << x):
                        mask |= bit
            if (col, row) in lights:
                out.append("◆", GOLD if col % 2 else LIME)
            elif mask:
                shade = int(5 * (1 - abs(row / height - .42) - abs(col / width - .6) * .65))
                out.append(chr(0x2800 + mask), colors[max(0, min(4, shade))])
            else:
                out.append("·" if col % 3 == 0 and row % 2 == 0 else " ", "#25332e")
    return out


class Meter(Static):
    """Clickable timeline or volume meter. Rendering never drives playback."""

    class Changed(Message):
        def __init__(self, meter, value):
            super().__init__()
            self.meter = meter
            self.value = value

    def __init__(self, *, id, total=0, progress=0):
        super().__init__(id=id, markup=False)
        self.total = total
        self.progress = progress

    def update(self, *, total=None, progress=None):
        if total is not None:
            self.total = total
        if progress is not None:
            self.progress = progress
        self.refresh()

    def render(self):
        width = self.size.width
        volume = self.id == "volume-meter"
        length = round(min(1, self.progress / self.total) * width) if self.total else 0
        bar = Text(no_wrap=True)
        for i in range(width):
            level = i / width
            color = (AQUA if level < .34 else LIME if level < .67 else GOLD)
            if volume:
                bar.append("▮", color if i < length else "#34413e")
            elif i == length and self.total:
                bar.append("●", WHITE)
            else:
                bar.append("━", color if i < length else "#37434a")
        return bar

    def on_click(self, event: events.Click):
        if self.total > 0 and self.size.width > 1:
            fraction = max(0, min(1, event.x / (self.size.width - 1)))
            self.post_message(self.Changed(self, self.total * fraction))


def track_cells(track, index, current, home):
    from sawstream.storage import fmt_dur

    title = str(track.get("title") or "Untitled")
    artist = str(track.get("author") or "Unknown artist")
    if artist in ("Local File", "Offline (Music)") and " - " in title:
        artist, title = title.split(" - ", 1)
    info = fmt_dur(track["duration"]) if track.get("duration") else "—"
    return (
        Text("▶" if current else f"{index + 1:02}", style=LIME if current else MUTED),
        Text(title, style=f"bold {LIME}" if current else WHITE, no_wrap=True, overflow="ellipsis"),
        Text(artist, style="#b3bfca", no_wrap=True, overflow="ellipsis"),
    ) + (() if home else (Text(info, style=MUTED),))


def hints(width, playing, tab="tab-np"):
    actions = {
        "tab-yt": "Watch", "tab-anime": "Sub", "tab-movies": "Watch",
        "tab-scraper": "Play",
    }
    shortcuts = [("/", "Search"), ("Enter", actions.get(tab, "Play"))]
    if tab == "tab-mirrors":
        shortcuts = [("/", "Check mirrors"), ("↑↓", "Browse")]
    elif tab == "tab-offline":
        shortcuts[0] = ("/", "Filter")
    elif tab == "tab-scraper":
        shortcuts[0] = ("/", "Channel")
    if playing:
        shortcuts += [("Space", "Pause"), ("[ ]", "Seek")]
    elif tab == "tab-np" and width >= 98:
        shortcuts += [("Shift+Enter", "Play from here")]
    elif tab != "tab-mirrors":
        shortcuts += [("↑↓", "Browse")]
    shortcuts += [("v", "Compact"), ("?", "Help"), ("q", "Quit")]
    result = Text(no_wrap=True)
    gap = "    " if width >= 88 else "  "
    for key, label in shortcuts:
        if cell_len(result.plain + gap + key + " " + label) > width:
            continue
        if result:
            result.append(gap)
        result.append(key, f"bold {LIME}")
        result.append(" " + label, "#cad2d9")
    return result
