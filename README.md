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
[![License: MIT](https://img.shields.io/badge/License-GPL--3.0--or--later-3fb950?style=flat-square)](LICENSE)

</div>

---

## Why SawStream?

Most CLI media wrappers hijack your terminal, dump raw `mpv` / PipeWire log spam, break whenever one scraper dies, and re-download the same song every time you replay it.

![SawStream home deck at 124 columns](docs/deck.png)

The deck opens on recent plays and featured tracks. Use the arrow keys and Enter to play a row, or press `/` to search or paste a link. Radio, Favorites and Offline are one click away. When playback starts the deck switches to artwork, playback controls and the queue. Clear the queue to return home.

The layout draws on [Snacks.nvim’s dashboard](https://github.com/folke/snacks.nvim/blob/main/docs/dashboard.md) and the keyboard-driven [spotify-player](https://github.com/aome510/spotify-player).

- **Headless `mpv`** — The deck uses one persistent IPC connection for playback events and controls. Cover art loads independently, and the deck prepares the next stream during playback.
- **Offline-First + Atomic Auto-Save** — Streams directly via `mpv` `stream-record` into a staging cache and atomically moves finished tracks into `~/Music` (so skipping a song early never leaves corrupt half-files behind). Replaying any saved track skips the network completely.
- **24-Bit Truecolor Cover Art** — Renders cropped, sharpened Unicode half-block (`▀`) thumbnails in memory and caches them locally so even offline tracks show artwork.
- **No-Login Spotify & Playlist Pipeline** — Paste a YouTube video, playlist (first 100 entries), or Spotify track/album/playlist URL straight into the bar to extract and queue every track in-process.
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

Run the same installer on Windows, macOS and Linux with Python 3.10+ and `venv`. Use `python3` in place of `python` if needed.

```sh
python -c "import urllib.request as u; exec(u.urlopen('https://raw.githubusercontent.com/5ivesaw/SawStream/main/install.py').read())"
```

This executes [install.py](install.py) from main. It installs into a per-user virtual environment, checks for mpv, FFmpeg and Deno, and invokes WinGet, Homebrew, apt, pacman or dnf where available. Linux can use npm for Deno. System packages may require administrator approval. Reopen your terminal and run `sawstream --doctor` to check PATH. The installer preserves existing launchers. From a checkout use `python install.py --local` for editable development.

The deck and Lite player use mpv named pipes on Windows and Unix sockets elsewhere. Linux desktop controls require MPRIS and live visualization uses PulseAudio or PipeWire. Anime and movie streaming need optional `ani-cli` and `lobster` executables on PATH. Catalog searches work without them. **Where to watch** opens a JustWatch search in the browser for the selected title. Set `SAWSTREAM_REGION` to a supported two-letter country code to change the default US catalog.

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
| `?` / `F1` | Show shortcuts / jump to current track |
| `Shift+Up/Down` | Reorder the focused queue |
| `Ctrl+S` / `Ctrl+O` | Save queue / restore and play from the saved track |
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

GPL-3.0-or-later © [5saw (5ivesaw)](https://github.com/5ivesaw)

## Provider fallback and diagnostics

Open tab **8** to probe actual metadata endpoints and view latency, HTTP failures and invalid responses. A successful search check cannot guarantee that a particular stream will play.

- Music search tries YouTube Music first. YouTube searches use yt-dlp and fall back to Piped and Invidious. Public search mirrors receive the search term when earlier providers fail. Only video IDs are used to build playback links. You can set `SAWSTREAM_PIPED` and `SAWSTREAM_INVIDIOUS` to comma-separated HTTPS origins, or set both to empty strings to disable third-party YouTube search fallback.
- Anime uses AniList, MyAnimeList and Kitsu. Movie and TV queries try IMDb, YTS catalogs and TVMaze. The external playback helpers have their own provider availability.
- After transport failures the catalog skips a failing host for 90 seconds. Up to 100 successful result sets are cached under the SawStream cache directory in `catalog/`. Results refresh after five minutes and can be reused for seven days if a search returns nothing. Cached metadata does not make video or audio playable offline.
- The deck refreshes a failed stream once on startup. For persistent failures check `sawstream --doctor` and rerun the installer to update dependencies.
