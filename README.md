<div align="center">

```text
 ███████╗ █████╗ ██╗    ██╗███████╗████████╗██████╗ ███████╗ █████╗ ███╗   ███╗
 ██╔════╝██╔══██╗██║    ██║██╔════╝╚══██╔══╝██╔══██╗██╔════╝██╔══██╗████╗ ████║
 ███████╗███████║██║ █╗ ██║███████╗   ██║   ██████╔╝█████╗  ███████║██╔████╔██║
 ╚════██║██╔══██║██║███╗██║╚════██║   ██║   ██╔══██╗██╔══╝  ██╔══██║██║╚██╔╝██║
 ███████║██║  ██║╚███╔███╔╝███████║   ██║   ██║  ██║███████╗██║  ██║██║ ╚═╝ ██║
 ╚══════╝╚═╝  ╚═╝ ╚══╝╚══╝ ╚══════╝   ╚═╝   ╚═╝  ╚═╝╚══════╝╚═╝  ╚═╝╚═╝     ╚═╝
```

**An offline-first, multi-mirror terminal media hub for YouTube, Music, Spotify links, Anime, and Movies/TV.**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10+-ff2e43?style=flat-square&logo=python&logoColor=white)](https://python.org)
[![Textual TUI](https://img.shields.io/badge/UI-Textual_TUI-16161a?style=flat-square)](https://textual.textualize.io)
[![License: MIT](https://img.shields.io/badge/License-MIT-3fb950?style=flat-square)](LICENSE)

</div>

---

## Why SawStream?

Most CLI media wrappers hijack your terminal, dump raw `mpv` / PipeWire log spam, break whenever one scraper dies, and re-download the same song every time you replay it.

**SawStream** runs everything inside one crimson-and-obsidian Textual TUI:

- **Headless `mpv`** — The deck uses one persistent Unix socket for playback events and controls. Cover art loads independently, and the deck prepares the next stream during playback.
- **Offline-First + Atomic Auto-Save** — Streams directly via `mpv` `stream-record` into a staging cache and atomically moves finished tracks into `~/Music` (so skipping a song early never leaves corrupt half-files behind). Replaying any saved track skips the network completely.
- **24-Bit Truecolor Cover Art** — Renders cropped, sharpened Unicode half-block (`▀`) thumbnails in memory and caches them locally so even offline tracks show artwork.
- **No-Login Spotify & Playlist Pipeline** — Paste any YouTube video, full playlist, or Spotify track/album/playlist URL straight into the bar to extract and queue every track in-process.
- **Music discovery** — The home feed opens with English picks. Search uses YouTube Music with YouTube as a fallback. Anime and movie tabs retain their own search providers.
- **Offline Vault, Favorites & Queue Deck** — Manage local files across `~/Music`, `~/Downloads`, `~/Videos/Anime`, and `~/Videos/Movies`, toggle Repeat (`OFF / ALL / ONE`), Shuffle, and Favorites.

---

## Architecture

```text
SawStream/
├── sawstream/
│   ├── app.py        # Textual TUI, live equalizer, keybindings & deck controls
│   ├── engine.py     # Persistent mpv IPC, media events, and atomic recording
│   ├── mirrors.py    # Search, media catalogs, and mirror health checks
│   ├── artwork.py    # In-memory Pillow 24-bit Truecolor half-block (▀) renderer + disk cache
│   └── storage.py    # Offline-first file lookup, atomic partial commits, settings & favorites
├── install.sh
├── pyproject.toml
└── requirements.txt
```

---

## Quick Install

Requires `python3`, `mpv`, and `ffmpeg`. YouTube streaming also uses a supported JavaScript runtime such as `deno`. The Anime and Movies tabs can optionally use `ani-cli` and `lobster`.

```bash
git clone https://github.com/5ivesaw/SawStream.git
cd SawStream
./install.sh
sawstream
```

## Music and gaming

```bash
yt                              # Full deck
yt radio                        # Start My Radio in the deck
yt -m radio                     # Compact player with My Radio
yt --lite                       # My Radio in standalone audio-only mpv
yt --lite "song name or URL"     # Audio-only mpv for a chosen track
yt --lite "$HOME/Music"          # Play a local folder in mpv
yt --download mp3 'https://www.youtube.com/watch?v=VIDEO_ID'
yt --download mp4 'https://www.youtube.com/watch?v=VIDEO_ID'
```

**My Radio** is available on the Deck and Music tabs, in compact mode, and with `a`. It uses local Harmony Music favorites and recent plays alongside SawStream's history. The deck picks a random seed from your listening profile, shuffles the YouTube Music recommendations, and refills the queue near the end. Each track uses its saved copy if available. If recommendations are unavailable, it uses saved tracks and English picks. Discovery uses English-oriented metadata, while explicit searches remain unrestricted.

Lite mode shuffles radio and shows a compact now-playing panel in an interactive terminal. Space pauses, `n` and `p` change tracks, and `q` quits. The desktop media panel receives the song, artist, available artwork, and playback controls through MPRIS.

Press `s` or use **Save** in the deck or compact view to change the saved preference. Start a session with `--save` or `--no-save` to override it. Turning saving on applies to the next stream. Turning it off discards the current partial recording. Finished recordings go to `~/Music`.

Compact mode keeps the visualizer off initially. Click **VIS** to toggle it or press `b` to change styles.

MP3 downloads go to `~/Music`. MP4 downloads go to `~/Downloads`.

---

## Keybindings

| Key | Action |
| :--- | :--- |
| `1` – `8` | Switch tabs (Deck, YouTube, Music, Anime, Movies, Offline, Scraper, Mirrors) |
| `a` | Start My Radio |
| `v` | Toggle compact mode |
| `Space` | Play / Pause |
| `n` / `p` | Next / Previous track in queue |
| `[` / `]` | Seek -10s / +10s |
| `-` / `=` | Volume Down / Up |
| `m` | Mute / Unmute |
| `r` | Cycle Repeat (`OFF` → `ALL` → `ONE`) |
| `z` | Shuffle queue |
| `f` | Toggle Favorite on current track |
| `s` | Toggle Auto-Save Music (`~/Music`) |
| `q` | Quit SawStream cleanly |

---

## License

MIT © [5saw (5ivesaw)](https://github.com/5ivesaw)
