"""Bounded, local-only ASCII animation for the home screen."""
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageOps
from rich.text import Text

from sawstream.storage import CONFIG_DIR

CAR = (
    r"      _____________      ",
    r"    _/___/__|__\___\_    ",
    r" __/______  |  ______\__ ",
    r"|[====]===\_V_/===[====]|",
    r"'-.______/#####\______.-'",
    r"  [__]             [__]  ",
)


def getaway(width, height, frame=0):
    """Scroll a skyline behind a coupe, with passing lane markers."""
    out = Text(no_wrap=True)
    left = (width - 25) // 2 + (0, 1, 1, 0, -1, -1)[frame // 4 % 6]
    top = height - 7
    for y in range(height):
        if y:
            out.append("\n")
        for x in range(width):
            u, v = x - left, y - top
            col = x + frame // 2
            roof = (col // 5 * 13 + (col // 5) ** 2) % 5
            char, color = " ", "#17262e"
            if v < 3 and y >= roof:
                char = "|" if col % 5 == 0 else ":" if (col + y) % 3 else "."
                color = "#548598" if (col // 5 + y) % 4 else "#ffab70"
            elif v == 3:
                char, color = "-", "#406775"
            elif v > 3:
                if abs(x - width // 2) == 11 + (v - 3) * 3:
                    char, color = ("/" if u < 12 else "\\"), "#62dfbc"
                elif (v - frame) % 3 == 0 and abs(x - width // 2) < 2:
                    char, color = "=", "#fbca74"
            if 0 <= v < 6 and 0 <= u < len(CAR[v]):
                ch = CAR[v][u]
                if ch != " " or (1 <= v <= 4 and 5 <= u < 20):
                    char, color = ch, ("#d0f64b" if v < 3 else "#84c9c5")
                    if v == 3 and (u < 7 or u > 17):
                        color = "#fffde0" if (u < 7) == (frame % 10 < 5) else "#ff8754"
                    if ch == "#":
                        color = "#416272"
            out.append(char, color)
    return out


@lru_cache(maxsize=1)
def _frames(filename, width, height):
    ramp = " .:-=+*#%@"
    frames = []
    try:
        path = Path(filename)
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
                small = ImageOps.fit(image.convert("RGB"), (width, 2 * height))
                small = small.resize((width, height))
                gray = small.convert("L")
                lines = ["".join(ramp[p * len(ramp) // 256] for p in row)
                         for row in (gray.crop((0, y, width, y+1)).tobytes()
                                     for y in range(height))]
                frames.extend([Text("\n".join(lines), style="#d0f64b", no_wrap=True)]
                              * max(1, min(10, round(image.info.get("duration", 100) / 100))))
    except (OSError, ValueError, SyntaxError, EOFError, IndexError, Image.DecompressionBombError):
        return ()
    return tuple(frames)


def scene(width, height, frame=0):
    frames = _frames(str(CONFIG_DIR / "home.gif"), width, height)
    return frames[frame % len(frames)] if frames else getaway(width, height, frame)
