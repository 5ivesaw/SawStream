"""Rendering helpers for the home screen and active queue."""

from rich.text import Text
from rich.cells import cell_len

# Seven-pixel letterforms rendered as pairs of terminal half blocks.
_FONT = {
    "S": (15, 16, 16, 14, 1, 1, 30),
    "A": (14, 17, 17, 31, 17, 17, 17),
    "W": (17, 17, 17, 21, 21, 21, 10),
    "T": (31, 4, 4, 4, 4, 4, 4),
    "R": (30, 17, 17, 30, 20, 18, 17),
    "E": (31, 16, 16, 30, 16, 16, 31),
    "M": (17, 27, 21, 21, 17, 17, 17),
}
_COLORS = ("#52e6c1", "#55e0d2", "#60d9e8", "#6ecdf9", "#83bcff",
           "#95afff", "#a9a2ff", "#ba99ff", "#cf94f6")


def banner(width: int) -> Text:
    if width < 62:
        return Text("♫   S A W S T R E A M", style="bold #63dfc4")
    logo = Text()
    wave = (1, 3, 5, 3, 1, 3, 7, 5, 3, 5, 3, 1, 3, 1)
    count = max(0, min(len(wave), (width - 67) // 4))
    for y in range(0, 8, 2):
        def bar(height):
            return " ▀▄█"[(abs(y - 3) <= height // 2) + 2 * (abs(y - 2) <= height // 2)]
        side = " ".join(map(bar, wave[:count]))
        if count:
            logo.append(side + "    ", "#3c998e")
        for i, letter in enumerate("SAWSTREAM"):
            rows = _FONT[letter] + (0,)
            if i:
                logo.append("  ")
            for bit in (16, 8, 4, 2, 1):
                index = bool(rows[y] & bit) + 2 * bool(rows[y + 1] & bit)
                logo.append(" ▀▄█"[index], _COLORS[i])
        if count:
            logo.append("    " + side[::-1], "#8863ab")
        if y < 6:
            logo.append("\n")
    return logo


def track_cells(track, index, current, home):
    title = str(track.get("title") or "Untitled")
    artist = str(track.get("author") or "Unknown artist")
    if artist in ("Local File", "Offline (Music)") and " - " in title:
        artist, title = title.split(" - ", 1)
    if home:
        info = "Offline" if track.get("local_path") else "Stream"
    else:
        from sawstream.storage import fmt_dur
        info = fmt_dur(track["duration"]) if track.get("duration") else "—"
    return (
        Text("▶" if current else f"{index + 1:02}", style="#65ebcc" if current else "#8391ad"),
        Text(title, style="bold #eff2ff" if current else "#e0e6f5", no_wrap=True, overflow="ellipsis"),
        Text(artist, style="#adb9d4", no_wrap=True, overflow="ellipsis"),
        Text(info, style="#66dfc3" if info == "Offline" else "#a7afff"),
    )


def hints(width, playing):
    shortcuts = [("/", "Search"), ("Space", "Pause") if playing else ("Enter", "Play"),
                 ("a", "Radio"), ("v", "Compact"), ("?", "Help"), ("q", "Quit")]
    result = Text()
    for key, label in shortcuts:
        if cell_len(result.plain) + len(key + label) + 5 > width:
            break
        if result:
            result.append("    ")
        result.append(key, "bold #71e6ce")
        result.append(" " + label, "#bcc6db")
    return result
