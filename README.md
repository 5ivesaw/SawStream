# SawStream

An offline-first terminal player for music, video, radio and your local media library.

![SawStream home screen with the keyboard shortcuts and track list](docs/deck.png)

[![Python 3.10+](https://img.shields.io/badge/Python-3.10+-d0f64b?style=flat-square&logo=python&logoColor=white)](https://python.org)
[![Textual TUI](https://img.shields.io/badge/UI-Textual_TUI-16161a?style=flat-square)](https://textual.textualize.io)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/License-GPL--3.0--or--later-3fb950?style=flat-square)](LICENSE)

## Using the deck

Select a track with the arrow keys. **Enter** plays one track. **Shift+Enter** queues the home list and starts at your selection. Press **/** to search or paste a link. The quick access panel opens radio, favorites, offline files and the last queue you saved.

![Playback view with a local audio check and Unicode animation](docs/player.png)

Click the progress bar to seek, or adjust the volume in the mixer. The playback strip stays available while you browse other tabs. **F1** returns to the current track. Use **v** for the compact player and **?** for shortcuts.

The animation is made of Unicode braille characters on every platform. Each terminal cell holds eight dots. Use a font with braille coverage and a wide terminal for more detail. At 124 columns and 18 rows or larger, the full deck keeps the animation beside playback controls. Smaller layouts prioritize controls.

SawStream reads short-term loudness from mpv. Sudden increases trigger a wide color sweep and a brief speed boost. Pausing freezes the animation, and seeking resets its timing. If the audio filter is unavailable, motion still follows the playback clock.

To use a custom animation, save a GIF as `~/.config/sawstream/home.gif` (Windows `$HOME\.config\sawstream\home.gif`) and restart. Overrides use the text renderer with up to 80 frames, 12 MB and two megapixels per frame. Live service checks are in **8 Mirrors**.

The layout draws on the keyboard navigation in [spotify-player](https://github.com/aome510/spotify-player) and the album art and pane layouts in [rmpc](https://github.com/mierak/rmpc).

## Features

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
│   ├── deck.py       # Wordmark, timeline and volume controls
│   ├── cinema.py     # TV guides, watchlist and local video resume
│   ├── scene.py      # Home animation and local GIF reader
│   ├── animation.dat # Packed animation samples
│   ├── pulse.py      # Track timing and loudness response
│   ├── player.tcss   # Responsive layouts, colors and focus states
│   ├── engine.py     # Persistent mpv IPC, media events, and atomic recording
│   ├── mirrors.py    # Search, media catalogs, and mirror health checks
│   ├── artwork.py    # In-memory Pillow 24-bit Truecolor half-block (▀) renderer + disk cache
│   └── storage.py    # Offline-first file lookup, atomic partial commits, settings & favorites
├── install.ps1
├── install.sh
├── pyproject.toml
└── requirements.txt
```

---

## Quick Install

[Latest release](https://github.com/5ivesaw/SawStream/releases/latest) · [All versions](https://github.com/5ivesaw/SawStream/releases)


Close SawStream first. These commands run the linked installers from main. They build a fresh environment, check the player with a silent local file and launch the installed copy.

**Windows 10 or 11 x64** · [PowerShell installer](install.ps1)

```powershell
irm https://raw.githubusercontent.com/5ivesaw/SawStream/main/install.ps1 | iex
```

The installer finds 64-bit Python or installs a signed Python build for your account. Use Windows Terminal for Unicode support. Setup logs are in `%LOCALAPPDATA%\SawStream\setup.log`.

**Linux** · [Bash installer](install.sh)

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/5ivesaw/SawStream/main/install.sh)"
```

Setup logs are in `~/.local/share/sawstream/setup.log`. Python 3.10+ with venv is required. The script can install Python on apt, dnf and pacman systems.

**macOS or manual repair** · [Python installer](install.py)

```sh
python3 -I -c "import urllib.request as u; exec(u.urlopen('https://raw.githubusercontent.com/5ivesaw/SawStream/main/install.py').read())" --repair --launch
```

The installer uses WinGet, Homebrew, apt, pacman or dnf where available. Linux can use npm for Deno. System packages may require administrator approval. The installer checks mpv, FFmpeg and Deno. If automatic installation is unavailable, install the missing tools on PATH.

`--repair` builds a fresh virtual environment. It leaves settings, history and media alone, saves the previous environment beside the new one and restores it if setup fails. Omit `--repair` for a regular update. From a checkout use `python install.py --local` for editable development.

The deck and Lite player use mpv named pipes on Windows and Unix sockets elsewhere. Linux desktop controls require MPRIS and live visualization uses PulseAudio or PipeWire. Anime and movie streaming need optional `ani-cli` and `lobster` executables on PATH. Catalog searches work without them. **Where to watch** opens a JustWatch search in the browser for the selected title. Set `SAWSTREAM_REGION` to a supported two-letter country code to change the default US catalog.

The installer checks existing MPV Player and WinGet folders, even if PATH has not refreshed. To see the exact interpreter, package and mpv in use, run `sawstream --doctor`. If another launcher takes precedence, use `& "$env:LOCALAPPDATA\SawStream\bin\sawstream.cmd"`.

## Movies and TV

Press **5** for Movies. Choose **TV** to search for a show, then press **Enter** to open its episode guide. Search within the guide for a name or a season such as `S02`. **Back** returns to the previous results. TV data comes from [TVmaze](https://www.tvmaze.com/) with Cinemeta fallback when an IMDb identifier is available.

![SawStream showing the episode guide, season filter and playback options](docs/movies.png)

- **± Watchlist** adds or removes the selected movie or series. The list stays on this device and opens offline.
- **Files** finds videos under `~/Videos/Movies`, including nested seasons. For automatic matching, name files like `Show Name/Season 1/S01E02 Title.mkv` or `Film Name (2024).mp4`.
- **Play season** starts at the selected file and plays consecutive episodes of that show in the same folder and season. A gap or duplicate episode number stops the playlist. Use **Watch** to play just one episode. The TV guide marks matching files as **Local** or shows their saved position.
- **Continue** lists local videos with a saved position, most recent first. Quit mpv with **q** to save progress. **Subs** sets the preferred language for local playback and Lobster.
- **Providers** opens a regional JustWatch search. Watch opens that search automatically when no local file or Lobster installation is available.
- With [Lobster](https://github.com/justchokingaround/lobster) installed, **Quality** sets the requested stream resolution and **Lobster history** opens its separate resume menu. For online TV, select the episode in the helper. Lobster controls its own providers, subtitle availability and downloads.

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

Compact mode keeps the visualizer off initially. Click **Visuals** to toggle it or press `b` to change styles.

MP3 downloads go to `~/Music`. MP4 downloads go to `~/Downloads`.

---

## Keybindings

| Key | Action |
| :--- | :--- |
| `1` – `8` | Switch tabs (Deck, YouTube, Music, Anime, Movies, Offline, Scraper, Mirrors) |
| `?` / `F1` | Show shortcuts / jump to current track |
| `/` / `Esc` | Focus the current search or filter / return to the results |
| `Enter` / `Shift+Enter` | Play the selected home track / queue the list from here |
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
| `f` | Open favorites from home or toggle the current track as a favorite |
| `s` | Toggle Auto-Save Music (`~/Music`) |
| `q` | Quit SawStream cleanly |

---

## License

GPL-3.0-or-later © [5saw (5ivesaw)](https://github.com/5ivesaw)

## Provider fallback and diagnostics

Open tab **8** to probe actual metadata endpoints and view latency, HTTP failures and invalid responses. A successful search check cannot guarantee that a particular stream will play.

- Music search tries YouTube Music first. YouTube searches use yt-dlp and fall back to Piped and Invidious. Public search mirrors receive the search term when earlier providers fail. Only video IDs are used to build playback links. You can set `SAWSTREAM_PIPED` and `SAWSTREAM_INVIDIOUS` to comma-separated HTTPS origins, or set both to empty strings to disable third-party YouTube search fallback.
- Anime uses AniList, MyAnimeList and Kitsu. Movie and TV searches try IMDb, two [Cinemeta](https://github.com/Stremio/stremio-addon-sdk/blob/master/docs/advanced.md) hosts and TVMaze. Movie highlights start with Cinemeta. Set `SAWSTREAM_CINEMETA` to comma-separated HTTPS origins to customize the movie catalog, or an empty string to disable it. The external playback helpers have their own provider availability.
- After transport failures the catalog skips a failing host for 90 seconds. Up to 100 successful result sets are cached under the SawStream cache directory in `catalog/`. Results refresh after five minutes and can be reused for seven days if a search returns nothing. Cached metadata does not make video or audio playable offline.
- The deck refreshes a failed stream once on startup. For persistent failures check `sawstream --doctor` and rerun the installer to update dependencies.
