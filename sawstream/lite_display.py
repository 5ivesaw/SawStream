"""Render Lite's compact terminal panel using pure ANSI escape sequences."""

import os
import sys

from sawstream.lyrics import active_line_at
from sawstream.storage import fmt_dur


class LiteDisplay:
    def __init__(self):
        self.panel = sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("TERM") not in (None, "dumb")
        self.color = self.panel and "NO_COLOR" not in os.environ
        self.last = ""
        self.notice = ""
        self.active = False

    def open(self):
        if self.panel:
            self._write("\x1b[?1049h\x1b[?25l\x1b[2J")
            self.active = True

    def close(self):
        if self.active:
            self._write("\x1b[?25h\x1b[?1049l")
            self.active = False
            if self.notice.startswith("Playback failed"):
                print(self.notice, file=sys.stderr)

    def message(self, text):
        self.notice = self._clean(text)
        if not self.panel:
            print(self.notice, flush=True)

    def render(self, *, auto_save, track=None, state=None, index=0, count=0):
        if not self.panel:
            return
        try:
            width, height = os.get_terminal_size(sys.stdout.fileno())
        except OSError:
            width, height = 80, 24
        inner = max(24, min(width - 4, 58))
        state = state or {}
        title = self._clean((track or {}).get("title", "My Radio"))
        artist = self._clean((track or {}).get("author", ""))
        if artist in {"Unknown", "Local File", "YouTube", "Offline (Music)"}:
            artist = ""
        playing = state.get("phase") == "playing"
        save_tag = "SAVE ON" if auto_save else "SAVE OFF"

        lines = []
        if self.color:
            border = "\x1b[38;2;78;88;106m"
            dim = "\x1b[38;2;140;150;170m"
            bright = "\x1b[1;38;2;240;244;252m"
            accent = "\x1b[38;2;130;170;255m"
            ok = "\x1b[38;2;125;211;168m"
            reset = "\x1b[0m"
        else:
            border = dim = bright = accent = ok = reset = ""

        header_left = "SAWSTREAM LITE"
        header_right = save_tag
        gap = max(1, inner - len(header_left) - len(header_right))
        lines.append(f"{border}╭{'─' * (inner + 2)}╮{reset}")
        lines.append(
            f"{border}│ {accent}{header_left}{' ' * gap}"
            f"{(ok if auto_save else dim)}{header_right}{reset} {border}│{reset}"
        )
        lines.append(f"{border}├{'─' * (inner + 2)}┤{reset}")
        lines.append(f"{border}│ {bright}{self._pad(title, inner)}{reset} {border}│{reset}")
        if artist:
            lines.append(f"{border}│ {dim}{self._pad(artist, inner)}{reset} {border}│{reset}")
        if playing:
            icon = "⏸ Paused" if state.get("paused") else "▶ Playing"
            source = "Offline" if (track or {}).get("local_path") else "Stream"
            vol = "Muted" if state.get("muted") else f"{int(round(state.get('vol') or 0))}%"
            meta = f"{icon}  ·  {source}  ·  {index + 1}/{max(count, 1)}  ·  Vol {vol}"
            elapsed, duration = state.get("pos") or 0, state.get("dur") or 0
            ratio = max(0.0, min(1.0, elapsed / duration)) if duration else 0.0
            times = f"{fmt_dur(elapsed)} / {fmt_dur(duration)}" if duration else fmt_dur(elapsed)
            bar_w = max(10, inner - len(times) - 2)
            filled = int(bar_w * ratio)
            bar = f"{accent}{'━' * filled}{border}{'─' * (bar_w - filled)}{reset}"
            lines.append(f"{border}│ {dim}{self._pad(meta, inner)}{reset} {border}│{reset}")
            lines.append(f"{border}│ {bar}  {dim}{times}{reset}{' ' * max(0, inner - bar_w - 2 - len(times))} {border}│{reset}")
            if (track or {}).get("lyrics_data"):
                cur_lyric, _ = active_line_at(track["lyrics_data"], int(elapsed * 1000))
                if cur_lyric:
                    lines.append(f"{border}│ {bright}♪ {self._pad(cur_lyric, max(1, inner - 2))}{reset} {border}│{reset}")
        if self.notice:
            lines.append(f"{border}│ {accent}{self._pad(self.notice, inner)}{reset} {border}│{reset}")
        lines.append(f"{border}├{'─' * (inner + 2)}┤{reset}")
        keys = "Space ⏯  n/p ⏭  ←/→ seek  ↑/↓ vol  s save  q quit"
        lines.append(f"{border}│ {dim}{self._pad(keys, inner)}{reset} {border}│{reset}")
        lines.append(f"{border}╰{'─' * (inner + 2)}╯{reset}")

        frame = "\n".join(f"\x1b[K{line}" for line in lines[:height])
        if frame != self.last:
            self._write(f"\x1b[H{frame}\x1b[J")
            self.last = frame

    def _pad(self, text, width):
        clipped = ""
        cells = 0
        for char in text:
            step = 2 if ord(char) >= 0x1100 and char not in "━─⏯⏭←→↑↓▶⏸·" else 1
            if cells + step > width:
                if width >= 1 and clipped:
                    clipped = clipped[:-1] + "…"
                break
            clipped += char
            cells += step
        return clipped + " " * max(0, width - cells)

    @staticmethod
    def _clean(value):
        return "".join(char for char in str(value or "") if char.isprintable())

    @staticmethod
    def _write(text):
        sys.stdout.write(text)
        sys.stdout.flush()
