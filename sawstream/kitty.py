"""Kitty graphics protocol. Upload once, then resize the terminal's virtual placement."""

from base64 import b64encode
import os
import zlib

from rich.segment import Segment
from rich.style import Style
from textual.strip import Strip

# Row indices from the kitty graphics protocol's rowcolumn-diacritics table.
ROWS = tuple(chr(int(code, 16)) for code in """
0305 030D 030E 0310 0312 033D 033E 033F 0346 034A 034B 034C 0350 0351 0352 0357
035B 0363 0364 0365 0366 0367 0368 0369 036A 036B 036C 036D 036E 036F 0483 0484
0485 0486 0487 0592 0593 0594 0595 0597 0598 0599 059C 059D 059E 059F 05A0 05A1
05A8 05A9 05AB 05AC 05AF 05C4 0610 0611 0612 0613 0614 0615 0616 0617 0657 0658
""".split())
CELL = "\U0010eeee"


def supported():
    return (os.getenv("KITTY_WINDOW_ID") and os.getenv("TERM") == "xterm-kitty"
            and not any(os.getenv(key) for key in ("TMUX", "STY", "SSH_CONNECTION", "NO_COLOR"))
            and os.getenv("SAWSTREAM_GRAPHICS", "auto") != "text")


def command(image_id, options, payload=""):
    return f"\033_G{options},i={image_id},q=2;{payload}\033\\"


def upload(image_id, frame, first, duration):
    """Send an opaque full frame. A continuation packet always carries its action."""
    payload = b64encode(zlib.compress(frame.convert("RGB").tobytes(), 1)).decode("ascii")
    action = "a=t" if first else "a=f"
    options = f"{action},f=24,s={frame.width},v={frame.height},o=z"
    if not first:
        options += f",z={duration}"
    chunks = []
    for offset in range(0, len(payload), 4096):
        more = int(offset + 4096 < len(payload))
        chunks.append(command(image_id, f"{options},m={more}", payload[offset:offset + 4096]))
        options = action
    if first:
        chunks.append(command(image_id, f"a=a,r=1,z={duration}"))
    return "".join(chunks)


def placeholders(image_id, width, height):
    # Kitty infers subsequent columns from the first cell in each row.
    ink = Style(color=f"#{image_id:06x}", bgcolor="#080b0e")
    rest = CELL * (width - 1)
    return tuple(Strip([Segment(CELL + row + rest, ink)], width) for row in ROWS[:height])
