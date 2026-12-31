import asyncio
import os
import random
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from urllib.parse import urlencode

from send2trash import send2trash
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.coordinate import Coordinate
from rich.text import Text
from textual.widgets import (
    Button,
    DataTable,
    Input,
    LoadingIndicator,
    Static,
    TabbedContent,
    TabPane,
)

from sawstream import cinema
from sawstream.deck import Meter, banner, hints, track_cells
from sawstream.scene import HomeAnimation, SIZE, cell_aspect, fit
from sawstream.dialogs import Dialog, HELP
from sawstream.artwork import idle_artwork, mini_idle_artwork
from sawstream.background import background as _background
from sawstream.desktop import DesktopPlayer, cover_uri, local_cover
from sawstream.download import download
from sawstream.engine import HeadlessMPV
from sawstream.library import SavedMusic
from sawstream.lyrics import active_line_at, fetch_lyrics, nudge_cached_offset
from sawstream.music import choose_station, english_feed, radio_tracks, track_from_video
from sawstream.mirrors import (
    extract_media_in_process,
    fetch_anime_feed,
    fetch_movies_feed,
    fetch_yt_feed,
    ping_all_mirrors,
    resolve_audio_stream,
)
from sawstream.scraper import (
    archive_channel_media,
    export_channel_scrape,
    scrape_channel_full,
)
from sawstream.storage import (
    ANIME_DIR,
    AUDIO_EXTS,
    MOVIE_DIR,
    VIDEO_DIR,
    extract_vid_id,
    commit_partial_recording,
    find_offline_file,
    fmt_dur,
    is_url,
    load_favorites,
    load_history,
    load_queue,
    save_queue,
    load_settings,
    make_partial_record_path,
    normalize_url,
    record_history,
    sanitize_filename,
    save_settings,
    scan_offline_library,
    toggle_favorite,
)
from sawstream.targets import clean_dropped_text, resolve_local_drop, resolve_target
from sawstream.visualizer import (
    STYLES as VIS_STYLES,
    THEMES as VIS_THEMES,
    AudioVisualizerEngine,
    render_visualizer,
)


def _cell(value) -> Text:
    """Keep literal metadata on one line as columns resize."""
    return Text(" ".join(str(value).splitlines()), no_wrap=True, overflow="ellipsis")


class SawStreamApp(App):
    CSS_PATH = Path(__file__).with_name("player.tcss")

    BINDINGS = [
        ("question_mark", "shortcuts", "Help"),
        ("f1", "current_track", "Playing"),
        ("shift+enter", "play_from_selection", "Play from here"),
        ("shift+up", "move_track(-1)", "Move up"),
        ("shift+down", "move_track(1)", "Move down"),
        ("ctrl+s", "save_queue", "Save queue"),
        ("ctrl+o", "restore_queue", "Restore queue"),
        ("q", "quit", "Quit"),
        ("v", "toggle_minimal", "Minimal Mode"),
        ("b", "cycle_vis_style", "Next Vis"),
        ("B", "prev_vis_style", "Prev Vis"),
        ("c", "cycle_vis_theme", "Color"),
        ("/", "open_quick_play", "Link/Search"),
        ("escape", "unfocus_inputs", "Unfocus"),
        ("space", "toggle_pause", "Play/Pause"),
        ("n", "next_track", "Next"),
        ("p", "prev_track", "Prev"),
        ("left", "seek_back_minimal", "-10s"),
        ("right", "seek_fwd_minimal", "+10s"),
        ("s", "toggle_save('auto_save_music')", "Save Music"),
        ("r", "cycle_repeat", "Repeat"),
        ("z", "shuffle_queue", "Shuffle"),
        ("f", "favorite_current", "Favorite"),
        ("a", "radio", "My Radio"),
        ("m", "toggle_mute", "Mute"),
        ("[", "seek_back", "-10s"),
        ("]", "seek_fwd", "+10s"),
        ("comma", "lyrics_earlier", "Sync-"),
        ("full_stop", "lyrics_later", "Sync+"),
        ("-", "vol_down", "Vol-"),
        ("=", "vol_up", "Vol+"),
        ("1", "switch_tab('tab-np')", "Deck"),
        ("2", "switch_tab('tab-yt')", "YouTube"),
        ("3", "switch_tab('tab-music')", "Music"),
        ("4", "switch_tab('tab-anime')", "Anime"),
        ("5", "switch_tab('tab-movies')", "Movies"),
        ("6", "switch_tab('tab-offline')", "Offline"),
        ("7", "switch_tab('tab-scraper')", "Scraper"),
        ("8", "switch_tab('tab-mirrors')", "Mirrors"),
    ]

    def __init__(self, start_minimal: bool = False, initial_target: str = "", start_radio: bool = False, save: bool | None = None):
        super().__init__()
        self.settings = load_settings()
        self._saved_preference = self.settings["auto_save_music"]
        if save is not None:
            self.settings["auto_save_music"] = save
        self.mpv = HeadlessMPV(initial_volume=self.settings.get("volume", 100))
        self.desktop = DesktopPlayer({
            "pause": self._desktop_pause,
            "next": lambda: self.action_next_track(from_desktop=True),
            "previous": lambda: self.action_prev_track(from_desktop=True),
            "stop": self._desktop_stop,
            "volume": self._desktop_volume,
            "seek": lambda secs: self.mpv.seek(secs),
            "set_position": lambda secs: self.mpv.seek_absolute(secs),
            "position": self.mpv.live_position_us,
            "nudge_lyrics": self._nudge_lyrics,
        })
        self.vis = AudioVisualizerEngine(num_bands=64)
        self.minimal_mode = start_minimal
        self.initial_target = initial_target
        self.start_radio = start_radio
        self._visualizer_enabled = False
        self._play_token = 0
        self._play_lock = threading.Lock()
        self._pending_first_frame = False
        self._player_view = None
        self._prefetch = None
        self._active_track = None
        self._radio_active = False
        self._radio_loading = False
        self._radio_waiting = False
        self._radio_generation = 0
        self._radio_seen: set[str] = set()
        self._radio_failures = 0
        self._radio_fallback = []

        self.vis_style = self.settings.get("vis_style", "SPEAK")
        if self.vis_style not in VIS_STYLES:
            self.vis_style = "SPEAK"
        self.vis_theme = self.settings.get("vis_theme", "CITRUS")
        if self.vis_theme not in VIS_THEMES:
            self.vis_theme = "CITRUS"

        self.queue: list[dict] = []
        self.queue_idx: int = -1
        self._home_tracks = []
        self._table_width = 0
        self._list_width = 0
        self._tab_names = {}
        self._volume_view = None
        self.is_loading_track = False
        self.is_playing_audio = False
        self._vis_idle_drawn = False
        self.current_source_tag = "IDLE"
        self._busy_count = 0
        self._loaded_tabs: set[str] = set()
        self._offline_items: list[dict] = []

        self.yt_rows = []
        self.music_rows = []
        self.anime_rows = []
        self.movie_rows = []
        self._movie_mode = "catalog"
        self._movie_items = []
        self._episode_feed = []
        self._movie_source = ""
        self._series = None
        for key, options in (("movie_quality", cinema.QUALITY), ("movie_subs", cinema.SUBS)):
            if self.settings.get(key) not in tuple(options):
                self.settings[key] = "Auto"
        self.offline_rows = []

        self.scrape_data: dict | None = None
        self.scrape_rows: list[dict] = []
        self.scrape_filter = "ALL"
        self.scrape_cancel = threading.Event()

    def _lbl(self, key: str, prefix: str) -> str:
        return f"{prefix.title()}   {'On' if self.settings.get(key) else 'Off'}"

    def _rep_lbl(self) -> str:
        return f"Repeat   {self.settings.get('repeat_mode', 'OFF').title()}"

    def _vis_lbl(self) -> str:
        idx = VIS_STYLES.index(self.vis_style) + 1
        return f"{idx} {self.vis_style.title()}"

    def _begin_work(self, msg: str) -> None:
        self._busy_count += 1
        self.set_status(msg)
        self.query_one("#loader", LoadingIndicator).add_class("active")

    def _end_work(self, msg: str = "") -> None:
        self._busy_count = max(0, self._busy_count - 1)
        # Cancelled HTTP workers can finish after the screen has been removed.
        if not self.query("#loader"):
            return
        if msg:
            self.set_status(msg)
            if self.minimal_mode and self.queue_idx < 0:
                self.query_one("#min-info", Static).update(msg[:96])
        if self._busy_count == 0:
            self.query_one("#loader", LoadingIndicator).remove_class("active")

    def set_status(self, text: str) -> None:
        self.query_one("#status-bar").set_class(not text, "empty")
        self.query_one("#status-bar", Static).update(text)
        if self.minimal_mode:
            self.query_one("#min-status", Static).update(text)

    def compose(self) -> ComposeResult:
        # --- FULL MODE CHROME ---
        yield LoadingIndicator(id="loader")

        with TabbedContent(id="tabs"):
            with TabPane("1 Deck", id="tab-np", classes="home"):
                with Horizontal(id="hero"):
                    with Vertical(id="heading"):
                        yield Static(id="welcome", markup=False)
                        with Horizontal(id="home-search"):
                            yield Static("❯", id="prompt")
                            yield Input(placeholder="Search music or paste a link", id="home-input")
                            yield Static("/", id="search-key")
                    with Horizontal(id="np-top"):
                        with Horizontal(id="record", classes="panel"):
                            yield Static(idle_artwork(), id="np-thumb", markup=False)
                            with Vertical(id="np-meta-box"):
                                yield Static("Ready to play", id="np-title", markup=False)
                                yield Static(id="np-author", markup=False)
                                yield Static(id="np-tech", markup=False)
                                with Horizontal(id="timeline"):
                                    yield Meter(id="np-progress")
                                    yield Static("0:00 / —", id="np-time", markup=False)
                                with Horizontal(id="np-controls"):
                                    yield Button("◀ Prev", id="ctl-prev")
                                    yield Button("Play", id="ctl-pause", classes="primary")
                                    yield Button("Next ▶", id="ctl-next")
                                    yield Button("♥ Like", id="ctl-fav")
                                    yield Button("Compact", id="ctl-minimal")
                        with Vertical(id="mixer", classes="panel rail"):
                            yield Static(id="volume-info")
                            yield Meter(id="volume-meter", total=150)
                            with Horizontal(id="volume-controls"):
                                yield Button("−", id="vol-down")
                                yield Button("Mute", id="vol-mute")
                                yield Button("+", id="vol-up")
                            yield Button(self._rep_lbl(), id="ctl-repeat")
                            yield Button(self._lbl("auto_save_music", "Save"), id="ctl-save-music",
                                         classes="on" if self.settings["auto_save_music"] else "")
                    yield HomeAnimation()
                with Horizontal(id="browse"):
                    yield DataTable(id="queue-table", cursor_type="row")
                    with Vertical(id="library", classes="panel rail"):
                        yield Button(id="home-radio")
                        yield Button(id="home-favs")
                        yield Button(id="home-offline")
                        yield Button(id="home-queue")
                    with Vertical(id="queue-actions", classes="panel rail"):
                        yield Button("▶  My radio", id="ctl-radio")
                        yield Button("♥  Favorites", id="q-favs")
                        yield Button("⇄  Shuffle", id="q-shuffle")
                        yield Button("↓  Save queue", id="q-save")
                        yield Button("−  Remove track", id="q-del")
                        yield Button("×  Clear queue", id="q-clear")

            with TabPane("2 YouTube", id="tab-yt"):
                with Horizontal(classes="toolbar"):
                    yield Input(placeholder="Search YouTube or paste a link", id="yt-input")
                    yield Button("Search", id="yt-search", classes="primary")
                    yield Button("Home", id="yt-home")
                yield DataTable(id="yt-table", cursor_type="row")
                with Horizontal(classes="actions"):
                    yield Button("▶ Video", id="yt-play-win", classes="primary")
                    yield Button("Play audio", id="yt-play-audio")
                    yield Button(self._lbl("auto_save_video", "SAVE VID"), id="ctl-save-video", classes="on" if self.settings["auto_save_video"] else "")
                    yield Button("↓ MP4", id="yt-dl")

            with TabPane("3 Music", id="tab-music"):
                with Horizontal(classes="toolbar"):
                    yield Input(placeholder="Search music or paste a link", id="music-input")
                    yield Button("Search", id="music-search", classes="primary")
                    yield Button("Picks", id="music-home")
                    yield Button("My radio", id="music-radio", classes="primary")
                yield DataTable(id="music-table", cursor_type="row")
                with Horizontal(classes="actions"):
                    yield Button("▶ Play", id="music-play", classes="primary")
                    yield Button("+ Queue", id="music-queue")
                    yield Button("Offline mix", id="music-offline")
                    yield Button("↓ MP3", id="music-dl")

            with TabPane("4 Anime", id="tab-anime"):
                with Horizontal(classes="toolbar"):
                    yield Input(placeholder="Search anime", id="anime-input")
                    yield Button("Search", id="anime-search", classes="primary")
                    yield Button("Trending", id="anime-home")
                yield DataTable(id="anime-table", cursor_type="row")
                with Horizontal(classes="actions"):
                    yield Button("▶ Sub", id="anime-sub", classes="primary")
                    yield Button("▶ Dub", id="anime-dub")
                    yield Button("Where to watch", id="anime-where")
                    yield Button(self._lbl("auto_save_anime", "SAVE ANIME"), id="ctl-save-anime", classes="on" if self.settings["auto_save_anime"] else "")

            with TabPane("5 Movies", id="tab-movies"):
                with Horizontal(classes="toolbar"):
                    yield Input(placeholder="Search movies or TV shows", id="movie-input")
                    yield Button("Search", id="movie-search", classes="primary")
                    yield Button("Trending", id="movie-catalog")
                    yield Button("TV", id="movie-tv")
                    yield Button("Watchlist", id="movie-list")
                    yield Button("Files", id="movie-local")
                    yield Button("Continue", id="movie-resume")
                yield DataTable(id="movie-table", cursor_type="row")
                with Horizontal(classes="actions"):
                    yield Button("Back", id="movie-back")
                    yield Button("▶ Watch", id="movie-stream", classes="primary")
                    yield Button("Play season", id="movie-season")
                    yield Button("± Watchlist", id="movie-bookmark")
                    yield Button("Providers", id="movie-where")
                    yield Button("Subs " + self.settings["movie_subs"], id="movie-subs")
                    yield Button("Quality " + self.settings["movie_quality"], id="movie-quality")
                    yield Button("Lobster history", id="movie-history")
                    yield Button(self._lbl("auto_save_movies", "SAVE MOVIE"), id="ctl-save-movies", classes="on" if self.settings["auto_save_movies"] else "")

            with TabPane("6 Offline", id="tab-offline"):
                with Horizontal(classes="toolbar"):
                    yield Input(placeholder="Filter saved files", id="offline-filter")
                    yield Button("Rescan", id="offline-rescan", classes="primary")
                    yield Button("Play all music", id="offline-play-all")
                yield DataTable(id="offline-table", cursor_type="row")
                with Horizontal(classes="actions"):
                    yield Button("▶ Play", id="offline-play", classes="primary")
                    yield Button("Trash…", id="offline-delete")

            with TabPane("7 Scraper", id="tab-scraper"):
                with Horizontal(classes="toolbar"):
                    yield Input(placeholder="Channel, playlist or @handle", id="scrape-input")
                    yield Button("Playlists", id="scrape-pl", classes="primary")
                    yield Button("Full scan", id="scrape-full")
                    yield Button("Stop", id="scrape-stop")
                with Horizontal(classes="actions"):
                    yield Button("All", id="sf-all")
                    yield Button("Lists", id="sf-playlists")
                    yield Button("Videos", id="sf-videos")
                    yield Button("Shorts", id="sf-shorts")
                    yield Button("+ All", id="scrape-queue", classes="primary")
                    yield Button("Watch", id="scrape-watch")
                    yield Button("Export", id="scrape-export")
                    yield Button("MP3", id="scrape-mp3")
                    yield Button("MKV", id="scrape-mkv")
                yield DataTable(id="scrape-table", cursor_type="row")

            with TabPane("8 Mirrors", id="tab-mirrors"):
                with Horizontal(classes="toolbar"):
                    yield Button("Check mirrors", id="mirror-check", classes="primary")
                yield DataTable(id="mirror-table", cursor_type="row")

        with Horizontal(id="dock"):
            yield Button("F1  Deck", id="dock-back")
            yield Static(id="dock-title", markup=False)
            yield Meter(id="dock-progress")
            yield Static(id="dock-time")
            yield Button("Pause", id="dock-pause", classes="primary")
            yield Button("Next ▶", id="dock-next")
        yield Static("", id="status-bar", markup=False, classes="empty")
        yield Static(id="shortcuts")

        # --- MINIMAL VISUALIZER + SPOTIFY-STYLE PLAYER DOCK ---
        with Vertical(id="minimal-view"):
            yield Static(id="min-welcome")
            yield Static("", id="min-vis", markup=False)
            yield Static("Ready", id="min-status", markup=False)
            with Horizontal(id="min-quick-row"):
                yield Input(
                    placeholder="Search music, paste a playlist or drop a file…",
                    id="min-quick",
                )
                yield Button("My radio", id="m-radio", classes="primary")
            with Horizontal(id="min-bar", classes="panel"):
                yield Static(mini_idle_artwork(), id="min-thumb", markup=False)
                with Vertical(id="min-meta"):
                    yield Static("Ready to play", id="min-title", markup=False)
                    yield Static("Search above or start Radio", id="min-author", markup=False)
                    yield Meter(id="min-progress")
                    yield Static("b  Visualizer    /  Search    v  Full deck", id="min-info", markup=False)
                    with Horizontal(id="min-controls"):
                        yield Button("◀", id="m-prev")
                        yield Button("Play", id="m-pause", classes="primary")
                        yield Button("▶", id="m-next")
                        yield Button("♥ Like", id="m-fav")
                        yield Button("Visuals", id="m-vis")
                        yield Button(self._lbl("auto_save_music", "SAVE"), id="m-save")
                        yield Button("Deck", id="m-full")

    def on_resize(self, event: events.Resize) -> None:
        if self.query("#min-welcome"):
            self._layout_deck(event.size)

    def _layout_deck(self, size):
        width, height = size
        tiny = height < 18 or width < 68
        screen = self.query_one("#tabs").screen
        for name, enabled in (("slim", width < 68), ("narrow", width < 90),
                              ("solo", width < 98), ("condensed", width < 114),
                              ("short", height < 30), ("tight", height < 22), ("tiny", tiny)):
            screen.set_class(enabled, name)
        usable = width - (0 if width < 68 else 2 if width < 90 else 4)
        show_scene = usable >= 52 and height >= 12
        compact = tiny or usable < 88
        wordmark = banner(9 if compact else 68 if usable >= 134 else 55)
        self.query_one("#welcome", Static).update(wordmark)
        logo_width = len(wordmark.plain.splitlines()[0])
        heading_width = max(26, min(40, usable // 2)) if compact else logo_width + 4
        heading_width = heading_width if show_scene else usable
        self.query_one("#heading").styles.width = heading_width
        hero = self.query_one("#hero")
        hero.styles.align_horizontal = "left" if show_scene else "center"
        minimum = 5 if tiny else 8 if height < 22 else 10
        available = min(64, height // 2 - 1)
        _, rows = fit(usable - heading_width, available, SIZE, cell_aspect())
        self._layout_animation(width, height, usable, max(minimum, rows) if show_scene else minimum,
                               usable - heading_width, show_scene)
        self.query_one("#min-welcome", Static).update(banner(width - 4))
        self.query_one("#min-welcome").display = not self._visualizer_enabled and height >= 19
        self._update_hints()
        if self._table_width != width:
            self._table_width = width
            self._player_view = None
            tabs = self.query_one("#tabs", TabbedContent)
            compact_names = ("Deck", "YT", "Music", "Anime", "Film", "Local", "Scan", "Hosts")
            for i, pane in enumerate(tabs.query(TabPane), 1):
                tab = tabs.get_tab(pane)
                name = self._tab_names.setdefault(pane.id, tab.label)
                label = f"{i} {compact_names[i-1]}" if width < 80 else name
                tab.label = str(i) if width < 64 else label
            rail = 0 if width < 68 else 23 if width < 90 else 28
            self._list_width = usable - (rail + 1 if rail else 0)
            for name, icon, text, key, ink in (
                ("radio", "▶", "My radio", "a", "#d0f64b"),
                ("favs", "♥", "Favorites", "f", "#ff9383"),
                ("offline", "↓", "Offline", "6", "#62dfbc"),
                ("queue", "↺", "Saved queue", "^O", "#ffc26a"),
            ):
                cells = 18 if width < 90 else 21
                self.query_one(f"#home-{name}", Button).label = Text.assemble(
                    (icon, ink), "  ", text.ljust(cells - 3 - len(key)), (key, "#a3b1bb"))
            self.refresh_queue_table()
            self._layout_lists(usable)

    def _update_hints(self):
        tab = self.query_one("#tabs", TabbedContent).active
        self.query_one("#dock").display = (not self.minimal_mode and tab != "tab-np"
                                          and 0 <= self.queue_idx < len(self.queue))
        self.query_one("#shortcuts", Static).update(hints(self.size.width, bool(self.queue), tab))

    def _show_volume(self, volume, muted=False):
        if self._volume_view == (volume, muted):
            return
        self._volume_view = (volume, muted)
        label = "Muted" if muted else "Volume"
        self.query_one("#volume-info", Static).update(f"{label}   {volume} / 150%")
        self.query_one("#volume-meter", Meter).update(progress=0 if muted else volume)
        self.query_one("#vol-mute", Button).label = "Sound" if muted else "Mute"

    @on(Meter.Changed)
    def _adjust_meter(self, event: Meter.Changed):
        if event.meter.id == "volume-meter":
            self._desktop_volume(round(event.value))
        elif self._active_track and not self.is_loading_track:
            self.mpv.seek_absolute(event.value)

    def _layout_lists(self, width, only=None):
        layouts = {
            "yt": (("Title", 55), ("Channel", 31), ("Time", 14)),
            "music": (("Track", 55), ("Artist", 31), ("Time", 14)),
            "anime": (("Title", 50), ("Episodes", 14), ("Score", 12), ("Status", 24)),
            "movie": self._movie_columns(),
            "offline": (("Type", 15), ("Title", 67), ("Size", 18)),
            "scrape": (("Section", 16), ("Playlist", 24), ("Title", 46), ("Time", 14)),
            "mirror": (("Service", 22), ("Endpoint", 42), ("Status", 19), ("Latency", 17)),
        }
        for name, layout in layouts.items():
            if only and only != name:
                continue
            table = self.query_one(f"#{name}-table", DataTable)
            rows = [table.get_row_at(i) for i in range(table.row_count)]
            selected = table.cursor_row
            available = width - 5 - 2 * len(layout)
            table.clear(columns=True)
            table.zebra_stripes = False
            for label, percent in layout:
                table.add_column(label, width=max(5, available * percent // 100))
            table.add_rows(rows)
            if rows:
                table.move_cursor(row=selected)

    def action_shortcuts(self):
        self.push_screen(Dialog("SawStream   /   Keyboard shortcuts", HELP))

    def action_play_from_selection(self):
        """Queue the displayed shelf without switching on continuous radio."""
        table = self.query_one("#queue-table", DataTable)
        if self.focused is table and not self.queue and self._home_tracks:
            self.replace_queue([row.copy() for row in self._home_tracks], index=table.cursor_row)

    def action_current_track(self):
        if self.minimal_mode:
            self._apply_minimal_mode(False, restore_focus=False)
        self.query_one("#tabs", TabbedContent).active = "tab-np"
        table = self.query_one("#queue-table", DataTable)
        table.focus()
        table.move_cursor(row=max(self.queue_idx, 0))

    def action_move_track(self, delta):
        table = self.query_one("#queue-table", DataTable)
        src = table.cursor_row
        dst = src + delta
        if self.focused is not table or not 0 <= dst < len(self.queue):
            return
        self.queue[src], self.queue[dst] = self.queue[dst], self.queue[src]
        if self.queue_idx in (src, dst):
            self.queue_idx = dst if self.queue_idx == src else src
        self.refresh_queue_table()
        table.move_cursor(row=dst)

    def action_save_queue(self):
        if not self.queue:
            self.set_status("Queue empty · Your saved queue is unchanged")
            return
        try:
            save_queue(self.queue, self.queue_idx)
            self.set_status(f"Saved {len(self.queue)} tracks · Ctrl+O to restore")
        except OSError as exc:
            self.set_status(f"Could not save queue: {exc}")

    def action_restore_queue(self):
        tracks, index = load_queue()
        if tracks:
            self.replace_queue(tracks, index=index)
        else:
            self.set_status("No saved queue · Ctrl+S to save one")

    def on_mount(self) -> None:
        self.run_worker(self.desktop.connect())
        # Repeated transport clicks should not be swallowed by a button animation.
        for button in self.query("#volume-controls Button, #np-controls Button, #min-controls Button, #dock Button"):
            button.active_effect_duration = 0
        for selector, label in {
            "library": "Quick access", "queue-actions": "Actions", "record": "Now playing",
            "mixer": "Mixer", "min-bar": "Player", "yt-table": "YouTube", "music-table": "Music",
            "anime-table": "Anime", "movie-table": "Movies & TV", "offline-table": "Offline files",
            "scrape-table": "Channel", "mirror-table": "Mirror health",
        }.items():
            self.query_one(f"#{selector}").border_title = label
        if not shutil.which("lobster"):
            for selector in ("#movie-history", "#movie-quality", "#ctl-save-movies"):
                self.query_one(selector).display = False
        self._layout_deck(self.size)
        self._show_volume(self.mpv.initial_volume)
        if not self.minimal_mode:
            self.query_one("#queue-table").focus()
        self.set_interval(0.25, self.poll_player)
        self._visualizer_timer = self.set_interval(0.067, self.tick_visualizer, pause=True)
        if self.minimal_mode:
            self._apply_minimal_mode(True)
        if self.start_radio:
            self.action_radio()
        elif self.initial_target:
            self.load_and_play_url(self.initial_target)

    def on_unmount(self) -> None:
        self._play_token += 1
        self.scrape_cancel.set()
        self.vis.stop()
        self.desktop.close()
        self.mpv.shutdown()

    # --- DIRECT DROP / PASTE ANYWHERE IN MINIMAL MODE ---
    def on_paste(self, event: events.Paste) -> None:
        """Lets you paste or drag-and-drop a playlist URL or audio file straight into Minimal Mode!"""
        if isinstance(self.focused, Input):
            return
        cleaned = clean_dropped_text(event.text)
        if not cleaned:
            return
        local_tracks = resolve_local_drop(cleaned)
        if local_tracks:
            event.stop()
            self.replace_queue(local_tracks)
            self.set_status(f"DROPPED {len(local_tracks)} LOCAL TRACK(S)")
            return
        if is_url(cleaned) or self.minimal_mode:
            event.stop()
            self.load_and_play_url(cleaned)

    # --- MINIMAL MODE & VISUALIZER CONTROLS ---
    def _apply_minimal_mode(self, enabled: bool, *, restore_focus=True) -> None:
        self.minimal_mode = enabled
        for cid in ("#status-bar", "#loader", "#tabs", "#shortcuts"):
            w = self.query_one(cid)
            w.add_class("hidden-in-minimal") if enabled else w.remove_class("hidden-in-minimal")

        mv = self.query_one("#minimal-view")
        if enabled:
            self._vis_idle_drawn = False
            mv.add_class("active")
            self.set_focus(None)
            self._refresh_visualizer()
        else:
            mv.remove_class("active")
            self._refresh_visualizer()
        self._player_view = None
        self._update_hints()
        if not enabled and restore_focus:
            self._focus_results()

    def action_toggle_minimal(self) -> None:
        if isinstance(self.focused, Input):
            return
        self._apply_minimal_mode(not self.minimal_mode)

    def _refresh_visualizer(self) -> None:
        panel = self.query_one("#min-vis", Static)
        panel.display = self._visualizer_enabled
        self.query_one("#min-welcome").display = not self._visualizer_enabled and self.size.height >= 19
        if self.minimal_mode and self._visualizer_enabled:
            self.vis.start()
            self._visualizer_timer.resume()
        else:
            self._visualizer_timer.pause()
            self.vis.stop()

    def _set_vis_style(self, new_style: str) -> None:
        self.vis_style = new_style
        self.settings["vis_style"] = self.vis_style
        self._vis_idle_drawn = False
        save_settings({**self.settings, "auto_save_music": self._saved_preference})
        self.query_one("#m-vis", Button).label = self._vis_lbl()
        if not self.minimal_mode:
            self.set_status(f"VISUALIZER: {self.vis_style} (Press 'v' for Minimal Mode)")

    def action_cycle_vis_style(self) -> None:
        if isinstance(self.focused, Input):
            return
        if not self.minimal_mode:
            self._apply_minimal_mode(True)
        if not self._visualizer_enabled:
            self._visualizer_enabled = True
            self._refresh_visualizer()
            self._set_vis_style(self.vis_style)
        else:
            idx = (VIS_STYLES.index(self.vis_style) + 1) % len(VIS_STYLES)
            self._set_vis_style(VIS_STYLES[idx])

    def action_prev_vis_style(self) -> None:
        if isinstance(self.focused, Input):
            return
        idx = (VIS_STYLES.index(self.vis_style) - 1) % len(VIS_STYLES)
        self._set_vis_style(VIS_STYLES[idx])

    def action_cycle_vis_theme(self) -> None:
        if isinstance(self.focused, Input):
            return
        idx = (VIS_THEMES.index(self.vis_theme) + 1) % len(VIS_THEMES)
        self.vis_theme = VIS_THEMES[idx]
        self.settings["vis_theme"] = self.vis_theme
        self._vis_idle_drawn = False
        save_settings({**self.settings, "auto_save_music": self._saved_preference})

    def action_open_quick_play(self) -> None:
        if isinstance(self.focused, Input):
            return
        if self.minimal_mode:
            self.query_one("#min-quick", Input).focus()
            return
        tab = self.query_one("#tabs", TabbedContent).active
        if tab == "tab-mirrors":
            self.check_mirrors()
            return
        if tab == "tab-np" and self.queue:
            self.action_switch_tab("tab-music")
            tab = "tab-music"
        self.query_one(f"#{tab} Input", Input).focus()

    def _focus_results(self):
        if not self.minimal_mode:
            tab = self.query_one("#tabs", TabbedContent).active
            if tab:
                self.query_one(f"#{tab} DataTable").focus()

    def action_unfocus_inputs(self) -> None:
        if self.minimal_mode:
            self.set_focus(None)
        else:
            self._focus_results()

    def tick_visualizer(self) -> None:
        if not self.minimal_mode or not self._visualizer_enabled or not self.is_playing_audio:
            return
        frame = self.vis.step(True)
        if frame["quiet"]:
            if self._vis_idle_drawn:
                return
            self._vis_idle_drawn = True
        else:
            self._vis_idle_drawn = False
        vis_widget = self.query_one("#min-vis", Static)
        w = max(24, vis_widget.size.width - 2)
        h = max(6, vis_widget.size.height)
        idx = VIS_STYLES.index(self.vis_style) + 1
        src = "LIVE PCM" if frame["live"] else ("REACTIVE" if self.is_playing_audio else "IDLE")
        tag = f"SAWSTREAM · {idx}/{len(VIS_STYLES)} {self.vis_style} · {self.vis_theme} · {src}"
        vis_widget.update(
            render_visualizer(frame, width=w, height=h, style_name=self.vis_style, theme=self.vis_theme, header_tag=tag)
        )

    @on(TabbedContent.TabActivated)
    def on_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        tid = event.pane.id
        self._update_hints()
        if not isinstance(self.focused, Input) or self.focused not in event.pane.query(Input):
            self._focus_results()
        if tid == "tab-offline" and not self._offline_items:
            self.scan_library()
        if tid in self._loaded_tabs:
            return
        if tid == "tab-yt" and not self.yt_rows:
            self._loaded_tabs.add(tid)
            self.load_yt("")
        elif tid == "tab-music" and not self.music_rows:
            self._loaded_tabs.add(tid)
            self.load_music(self.query_one("#music-input", Input).value.strip())
        elif tid == "tab-mirrors":
            self._loaded_tabs.add(tid)
            self.check_mirrors()
        elif tid == "tab-anime" and not self.anime_rows:
            self._loaded_tabs.add(tid)
            self.load_anime("")
        elif tid == "tab-movies" and not self.movie_rows:
            self._loaded_tabs.add(tid)
            self.load_movies("")

    def _layout_animation(self, width, height, usable, home_height, home_width, visible):
        self._home_layout = (width, height, usable, home_height, home_width, visible)
        animation = self.query_one(HomeAnimation)
        if self.queue:
            # Reserve the transport and volume controls before fitting the GIF.
            available = usable - (88 if width >= 98 else 58)
            visible = height >= 18 and available >= 32
            home_width = min(available, round(max(11, height * .42) * SIZE[0] * cell_aspect() / SIZE[1]))
            home_height = 8 if height < 18 or width < 68 else 11
            if visible:
                home_height = max(11, fit(home_width, height // 2, SIZE, cell_aspect())[1])
        self.query_one("#np-thumb").display = not (self.queue and visible) and width >= 68 and height >= 18
        self.query_one("#hero").styles.height = home_height
        animation.styles.width = max(1, home_width)
        animation.display = visible

    def refresh_queue_table(self) -> None:
        t = self.query_one("#queue-table", DataTable)
        home = not self.queue
        pane = self.query_one("#tab-np")
        pane.set_class(home, "home")
        pane.set_class(not home, "playing")
        if hasattr(self, "_home_layout"):
            self._layout_animation(*self._home_layout)
        if home:
            recent = [r for r in load_history() if r.get("title") and
                      (r.get("webpage_url") or r.get("local_path"))][:30]
            self._home_tracks = recent
            label = "Recently played"
            if len(recent) < 8:
                known = {row.get("id") for row in recent}
                self._home_tracks = recent + [row for row in english_feed() if row["id"] not in known]
                label = "Recent and featured" if recent else "Featured tracks"
        else:
            label = f"Queue  {self.queue_idx + 1}/{len(self.queue)}"
        t.border_title = label
        self._update_hints()
        rows = self._home_tracks if home else self.queue
        t.border_subtitle = f"{len(rows)} tracks" if home else ""
        index = t.cursor_row if home else max(0, self.queue_idx)
        t.clear(columns=True)
        # Four cells for frame/padding and one for the scrollbar.
        available = self._list_width - 5 - 5 - (10 if not home else 0) - 4
        artist = max(7, available * 2 // 5)
        t.add_column("#", width=3)
        t.add_column("Track", width=max(6, available - artist))
        t.add_column("Artist", width=artist)
        if not home:
            t.add_column("Time", width=8)
        t.add_rows(track_cells(row, i, not home and i == self.queue_idx, home)
                   for i, row in enumerate(rows))
        t.move_cursor(row=min(index, len(rows) - 1))

    def refresh_offline_table(self, needle: str = "") -> None:
        all_items = self._offline_items
        q = needle.lower().strip()
        self.offline_rows = [it for it in all_items if not q or q in it["title"].lower() or q in it["kind"].lower()]
        t = self.query_one("#offline-table", DataTable)
        t.clear()
        shown = len(self.offline_rows)
        t.border_subtitle = f"{shown} of {len(all_items)} files" if q else f"{shown} files"
        for it in self.offline_rows:
            t.add_row(it["kind"], _cell(it["title"]), it["size"])

    @work(group="offline_scan", exclusive=True)
    async def scan_library(self):
        table = self.query_one("#offline-table", DataTable)
        table.border_subtitle = "Scanning library…"
        try:
            self._offline_items = await _background(scan_offline_library)
        except OSError as error:
            table.border_subtitle = _cell(f"Scan failed · {error}")
            return
        self.refresh_offline_table(self.query_one("#offline-filter", Input).value)

    def refresh_scrape_table(self) -> None:
        t = self.query_one("#scrape-table", DataTable)
        t.clear()
        if not self.scrape_data:
            self.scrape_rows = []
            return
        f = self.scrape_filter
        self.scrape_rows = [x for x in self.scrape_data.get("items", []) if f == "ALL" or x.get("section") == f]
        for x in self.scrape_rows:
            t.add_row(x["section"], _cell(x["playlist"] or "—"), _cell(x["title"]), fmt_dur(x["duration"]))

    def _desktop_stop(self) -> None:
        self._play_token += 1
        self.is_loading_track = False
        self.is_playing_audio = False
        self._active_track = None
        self._pending_first_frame = False
        self.mpv.stop()
        self._finalize_track(self._play_token - 1)
        for selector in ("#np-progress", "#min-progress", "#dock-progress"):
            self.query_one(selector, Meter).update(total=0, progress=0)
        for selector in ("#m-pause", "#ctl-pause", "#dock-pause"):
            self.query_one(selector, Button).label = "Play"
        self.query_one("#np-time", Static).update("0:00 / —")
        for selector in ("#np-tech", "#min-info", "#dock-time"):
            self.query_one(selector, Static).update("Stopped")

    def _reset_selection(self, index=0):
        self._cancel_radio()
        self._request_target()
        self._desktop_stop()
        self.set_status("")
        self.queue_idx = min(index, len(self.queue) - 1)
        selected = self.queue[self.queue_idx] if self.queue else {}
        title = selected.get("title") or "Ready to play"
        author = selected.get("author") or "Search above or start Radio"
        for selector in ("#np-title", "#min-title", "#dock-title"):
            self.query_one(selector, Static).update(title)
        for selector in ("#np-author", "#min-author"):
            self.query_one(selector, Static).update(author)
        self.query_one("#np-thumb", Static).update(idle_artwork())
        self.query_one("#min-thumb", Static).update(mini_idle_artwork())
        self.query_one("#min-status", Static).update("")
        self.refresh_queue_table()
        self.query_one("#queue-table").focus()

    def poll_player(self) -> None:
        state = self.mpv.snapshot_state()
        active = 0 <= self.queue_idx < len(self.queue)
        current = self._active_track if active and state.get("token") == self._play_token else None
        self.desktop.publish(current, state, next_track=self.queue_idx + 1 < len(self.queue),
                             previous=self.queue_idx > 0)
        if not active:
            return
        if state.get("token") != self._play_token or self.is_loading_track:
            return
        phase = state.get("phase")
        if phase in {"eof", "error"}:
            if not self._pending_first_frame and self._active_track is None:
                return
            self._pending_first_frame = False
            self._active_track = None
            self.is_playing_audio = False
            for selector in ("#m-pause", "#ctl-pause", "#dock-pause"):
                self.query_one(selector, Button).label = "Play"
            self._finalize_track(self._play_token)
            if phase == "error" and self._pending_stream_retry and not state.get("pos"):
                self._prefetch = None
                self.play_queue_index(self.queue_idx, retry=True)
                self.set_status("Stream failed · Trying another audio format…")
                return
            if phase == "error":
                self._track_failed(state.get("error", "Playback failed"))
            else:
                self._advance_finished()
            return
        if phase != "playing":
            return
        if self._pending_first_frame:
            self._pending_first_frame = False
            self._pending_stream_retry = False
            self._radio_failures = 0
            self._save_history(self._active_track)
            self.set_status("")
            self._prefill_radio()
            self._load_lyrics(
                self._play_token,
                self._active_track,
                state.get("tags") or {},
                float(state.get("dur") or self._active_track.get("duration") or 0),
            )

        pos_f = float(state.get("pos") or 0)
        pos = int(pos_f)
        dur = int(state.get("dur") or self.queue[self.queue_idx].get("duration") or 0)
        paused = bool(state.get("paused"))
        muted = bool(state.get("muted"))
        self.is_playing_audio = not (paused or muted)
        vol = int(state.get("vol") or 0)
        if self.minimal_mode and self._active_track and self._active_track.get("lyrics_data"):
            cur_line, _ = active_line_at(self._active_track["lyrics_data"], int(pos_f * 1000))
            if cur_line and cur_line != getattr(self, "_last_min_lyric", None):
                self._last_min_lyric = cur_line
                self.query_one("#min-status", Static).update(f"♪  {cur_line}")
        player_view = (pos, dur, paused, muted, vol, self.current_source_tag, self.queue_idx, len(self.queue))
        if player_view == self._player_view:
            return
        self._player_view = player_view
        self._prefetch_next()
        self._show_volume(vol, muted)
        if dur and not self.queue[self.queue_idx].get("duration"):
            self.queue[self.queue_idx]["duration"] = dur
            self.query_one("#queue-table", DataTable).update_cell_at(
                Coordinate(self.queue_idx, 3), Text(fmt_dur(dur)))
        state_label = "Paused" if paused else "Playing"
        queue_label = f"Track {self.queue_idx + 1}/{len(self.queue)}"
        volume = "Muted" if muted else f"Vol {vol}%"
        time_label = f"{fmt_dur(pos)} / {fmt_dur(dur)}"
        for selector in ("#m-pause", "#ctl-pause", "#dock-pause"):
            self.query_one(selector, Button).label = "Play" if paused else "Pause"
        self.query_one("#dock-time", Static).update(time_label)
        self.query_one("#dock-progress", Meter).update(total=dur, progress=min(pos, dur))
        if self.minimal_mode:
            self.query_one("#min-info", Static).update(f"{time_label}  ·  {state_label}  ·  {queue_label}  ·  {volume}")
            self.query_one("#min-progress", Meter).update(total=dur, progress=min(pos, dur))
        else:
            extra = volume if self.size.width < 98 or self.size.height < 18 else queue_label
            self.query_one("#np-tech", Static).update(f"{state_label}  ·  {self.current_source_tag}  ·  {extra}")
            self.query_one("#np-time", Static).update(time_label)
            self.query_one("#np-progress", Meter).update(total=dur, progress=min(pos, dur))

    def _prefetch_next(self) -> None:
        next_index = self.queue_idx + 1
        if next_index >= len(self.queue) or self.settings.get("repeat_mode") == "ONE" and not self._radio_active:
            return
        track = self.queue[next_index]
        url = track.get("webpage_url")
        if not url or track.get("local_path"):
            return
        if self._prefetch:
            previous_url, started, future = self._prefetch
            if not future.done() or (url == previous_url and time.monotonic() - started < 600):
                return
        future = Future()
        self._prefetch = (url, time.monotonic(), future)
        self._prepare_audio(url, track.copy(), future)

    @work
    async def _prepare_audio(self, url: str, track: dict, future: Future):
        resolved = None
        try:
            if not (await asyncio.to_thread(lambda: SavedMusic().find(track))).get("local_path"):
                resolved = await _background(resolve_audio_stream, url)
        except Exception:
            pass
        finally:
            future.set_result(resolved)
        # Warm the lyrics disk cache for the upcoming track so transitions are instant.
        try:
            upcoming = track.copy()
            if isinstance(resolved, dict):
                upcoming.update({k: v for k, v in resolved.items() if k not in ("stream_url", "http_headers")})
            await _background(fetch_lyrics, upcoming)
        except Exception:
            pass

    def _resolve_audio(self, url: str) -> dict | None:
        preparation = self._prefetch
        if preparation and preparation[0] == url and time.monotonic() - preparation[1] < 600:
            try:
                resolved = preparation[2].result(timeout=18)
                if resolved:
                    return resolved.copy()
            except TimeoutError:
                pass
        return resolve_audio_stream(url)

    @work(thread=True)
    def _save_history(self, track: dict):
        try:
            record_history(track)
        except OSError:
            pass

    @work(thread=True)
    def _finalize_track(self, token: int):
        with self._play_lock:
            if self.mpv.snapshot_state().get("token") == token and self.mpv.finalize_recording():
                self.call_from_thread(self.scan_library)

    def _advance_finished(self) -> None:
        repeat = self.settings.get("repeat_mode")
        if repeat == "ONE" and not self._radio_active:
            self.play_queue_index(self.queue_idx)
        elif self.queue_idx + 1 < len(self.queue):
            self.play_queue_index(self.queue_idx + 1)
        elif self._radio_active:
            self._radio_waiting = True
            if not self._radio_loading:
                self._prefill_radio()
        elif repeat == "ALL":
            self.play_queue_index(0)
        else:
            self.set_status("Queue finished")
            self.query_one("#np-tech", Static).update("Queue finished")
            self.query_one("#dock-time", Static).update("Finished")
            self.query_one("#min-info", Static).update("Queue finished")

    def _cancel_radio(self) -> None:
        self.workers.cancel_group(self, "radio")
        self._radio_generation += 1
        self._radio_active = self._radio_loading = self._radio_waiting = False

    def action_radio(self) -> None:
        self._request_target()
        self._cancel_radio()
        seed, fallback = choose_station(self._radio_seen)
        self._radio_active = True
        self._radio_failures = 0
        self._radio_fallback = fallback
        self.queue = [seed]
        self.play_queue_index(0)
        self._prefill_radio()

    def _prefill_radio(self) -> None:
        if not self._radio_active or self._radio_loading or len(self.queue) - self.queue_idx > 3:
            return
        seed = next((track for track in reversed(self.queue) if track.get("id")), None)
        if seed is None:
            self._cancel_radio()
            return
        self._radio_seen.update(track["id"] for track in self.queue if track.get("id"))
        self._radio_loading = True
        self._load_radio(self._radio_generation, seed)

    @work(group="radio", exclusive=True)
    async def _load_radio(self, generation: int, seed: dict):
        tracks = await _background(radio_tracks, seed)
        self._extend_radio(generation, tracks)

    def _extend_radio(self, generation: int, tracks: list[dict]) -> None:
        if generation != self._radio_generation:
            return
        self._radio_loading = False
        known = self._radio_seen | {track.get("id") for track in self.queue}
        fresh = [track for track in tracks if track["id"] not in known]
        source = "YouTube Music Radio"
        if not fresh:
            fresh = [track for track in self._radio_fallback if track["id"] not in known]
            source = "Library and English picks"
        if fresh:
            self.queue.extend(fresh)
            self.refresh_queue_table()
            self.set_status(f"{source} · Added {len(fresh)} tracks")
            if self._radio_waiting:
                self._radio_waiting = False
                self.play_queue_index(self.queue_idx + 1)
        elif self._radio_waiting:
            self._cancel_radio()
            self.set_status("Radio finished")

    def _track_failed(self, error: str) -> None:
        self._pending_first_frame = False
        self._active_track = None
        self.is_playing_audio = False
        self.set_status(f"Playback failed: {error}")
        self.query_one("#min-info", Static).update("Playback failed")
        self.query_one("#np-tech", Static).update("Playback failed")
        self.query_one("#dock-time", Static).update("Failed")
        if self._radio_active:
            self._radio_failures += 1
            if self._radio_failures < 3:
                self._advance_finished()
            else:
                self._cancel_radio()

    # --- WORKERS ---
    @work(group="yt", exclusive=True)
    async def load_yt(self, query: str):
        await self._load_feed(query, music=False)

    @work(group="music", exclusive=True)
    async def load_music(self, query: str):
        await self._load_feed(query, music=True)

    async def _load_feed(self, query: str, *, music: bool) -> None:
        table = self.query_one("#music-table" if music else "#yt-table", DataTable)
        table.border_subtitle = "Searching…" if query else "Loading picks…"
        try:
            if is_url(query) and not music:
                tracks = await _background(extract_media_in_process, query)
                rows = [(track["title"], track["author"], fmt_dur(track["duration"]), track["webpage_url"]) for track in tracks]
                source = "Direct URL"
            else:
                rows, source = await _background(fetch_yt_feed, query, music_only=music)
            if music:
                self.music_rows = rows
            else:
                self.yt_rows = rows
            table.clear()
            table.add_rows((_cell(title), _cell(artist), "—" if duration == "0:00" else duration)
                           for title, artist, duration, _ in rows)
            count = "1 result" if len(rows) == 1 else f"{len(rows) or 'No'} results"
            table.border_subtitle = _cell(f"{count} · {source}")
        except Exception as error:
            table.border_subtitle = _cell(f"Search failed · {error}")

    @work(group="anime", exclusive=True)
    async def load_anime(self, query: str):
        await self._catalog_results("anime", query, fetch_anime_feed)

    @work(group="movies", exclusive=True)
    async def load_movies(self, query="", mode="catalog", series=None):
        table = self.query_one("#movie-table", DataTable)
        table.border_subtitle = "Loading…"
        try:
            if mode == "catalog":
                feed, source = await _background(fetch_movies_feed, query)
                rows = [cinema.Entry(*row) for row in feed]
            elif mode == "tv":
                feed, source = await _background(cinema.tv_feed, query)
                rows = [cinema.Entry(*row[:4], row[0], show_id=row[4]) for row in feed]
            elif mode == "episodes":
                feed, source = await _background(cinema.tv_feed, series.show_id, episodes=True)
                rows = await _background(cinema.guide, MOVIE_DIR, series, feed)
                source = f"{series.title} · {source}"
            elif mode == "list":
                rows, source = cinema.watchlist(), "Watchlist"
            else:
                rows = await _background(cinema.local_entries, MOVIE_DIR, mode == "resume")
                source = "Continue watching" if mode == "resume" else str(MOVIE_DIR)
        except (OSError, ValueError, TypeError) as exc:
            table.border_subtitle = _cell(f"Could not load titles · {exc}")
            return
        self._movie_mode = mode
        self._series = series
        self._episode_feed = feed if mode == "episodes" else []
        self._movie_source = source
        self._movie_items = rows
        search = self.query_one("#movie-input", Input)
        search.placeholder = {"tv": "Search TV shows", "episodes": "Filter season or episode (S02)",
                              "catalog": "Search movies or TV"}.get(mode, "Filter these titles")
        self._render_movies(query if mode not in ("catalog", "tv") else "")
        if self.query_one("#tabs").active == "tab-movies" and not search.has_focus:
            table.focus()

    def _render_movies(self, query=""):
        table = self.query_one("#movie-table", DataTable)
        needle = query.strip().casefold()
        self.movie_rows = [row for row in self._movie_items if needle in " ".join(row.cells).casefold()]
        table.clear()
        mode = self._movie_mode
        table.border_title = {"tv": "TV shows", "episodes": "Episodes", "list": "Watchlist",
                              "local": "Local videos", "resume": "Continue watching"}.get(mode, "Movies & TV")
        table.border_subtitle = _cell(f"{len(self.movie_rows)} results · {self._movie_source}")
        self.query_one("#movie-back").display = mode == "episodes"
        self.query_one("#movie-season").display = any(
            row.path and cinema.EPISODE.search(row.path.stem.replace("_", " ")) for row in self.movie_rows
        )
        self.query_one("#movie-bookmark").display = mode not in ("local", "resume")
        self.query_one("#movie-stream", Button).label = "Episodes" if mode == "tv" else "▶ Watch"
        for name in ("catalog", "tv", "list", "local", "resume"):
            self.query_one("#movie-" + name).set_class(mode == name, "on")
        self._layout_lists(table.size.width or self.size.width - 4, only="movie")
        table.add_rows(tuple(map(_cell, row.cells)) for row in self.movie_rows)

    def _movie_columns(self):
        if self._movie_mode in ("local", "resume"):
            return (("File", 54), ("Resume", 15), ("Size", 17), ("Type", 14))
        if self._movie_mode == "episodes":
            return (("Episode", 47), ("Air date", 21), ("Rating", 14), ("Local / min", 18))
        return (("Title", 48), ("Year", 12), ("Rating", 14), ("Genre", 26))

    def _search_movies(self, query):
        if self._movie_mode in ("catalog", "tv"):
            self.load_movies(query, self._movie_mode)
        else:
            self._render_movies(query)
        self.query_one("#movie-table").focus()

    def _selected_movie(self):
        index = self.query_one("#movie-table", DataTable).cursor_row
        return self.movie_rows[index] if 0 <= index < len(self.movie_rows) else None

    def _movie_action(self, action):
        search = self.query_one("#movie-input", Input)
        if action in ("catalog", "tv", "local", "list", "resume", "back"):
            value = search.value.strip() if action == "tv" and self._movie_mode == "catalog" else ""
            if action == "back":
                action, value = self._movie_previous
            search.value = value
            self.load_movies(value, action)
        elif action == "search":
            self._search_movies(search.value.strip())
        elif action == "history":
            self.launch_movie(None)
        elif action in ("quality", "subs"):
            choices = cinema.QUALITY if action == "quality" else tuple(cinema.SUBS)
            key = "movie_" + action
            current = self.settings.get(key, "Auto")
            value = choices[(choices.index(current) + 1) % len(choices)]
            self.settings[key] = value
            save_settings({**self.settings, "auto_save_music": self._saved_preference})
            self.query_one("#movie-" + action, Button).label = f"{action.title()} {value}"
        elif row := self._selected_movie():
            if action == "bookmark":
                item = self._series or row
                try:
                    added = cinema.toggle(item)
                except OSError as error:
                    self.set_status(f"Watchlist unavailable · {error}")
                    return
                self.set_status(("Added to watchlist · " if added else "Removed from watchlist · ") + item.query)
                if self._movie_mode == "list":
                    self.load_movies(search.value, "list")
            elif action == "where":
                self._where_to_watch(row.query)
            elif action == "season":
                if row.path:
                    self._play_season(row.path)
                else:
                    self.set_status("Select an episode saved on this device")
            elif action == "stream":
                if row.show_id:
                    self._movie_previous = self._movie_mode, search.value
                    search.value = ""
                    self.load_movies("", "episodes", row)
                elif row.path:
                    self._play_movie_file(row.path)
                else:
                    episode = row.title.split()[0] if self._series else ""
                    self._resolve_movie(row.query, self._series.year if self._series else row.year, episode)
        elif action == "where" and search.value.strip():
            self._where_to_watch(search.value.strip())
        else:
            self.set_status("Select a title first")

    @work(group="movie-play", exclusive=True)
    async def _resolve_movie(self, title, year, episode):
        local = await _background(cinema.match_local, MOVIE_DIR, title, year, episode)
        if local:
            self._play_movie_file(local)
        else:
            if episode:
                self.set_status(f"Select {episode} in the provider")
            self.launch_movie(title, checked=True)

    @work(group="movie-play", exclusive=True)
    async def _play_season(self, path):
        try:
            paths = await _background(cinema.season_files, MOVIE_DIR, path)
            if len(paths) < 2:
                self.set_status("No consecutive local episodes found · Use Watch for one file")
                return
            self._play_movie_file(path, paths[1:])
        except OSError as error:
            self.set_status(f"Cannot read season · {error}")

    def _play_movie_file(self, path, following=()):
        try:
            if not path.is_file():
                raise FileNotFoundError(path)
            cmd = ["mpv.exe" if os.name == "nt" else "mpv",
                   *cinema.player_args(path, self.settings["movie_subs"], following)]
            process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._observe_video(process)
            label = f"Playing {len(following) + 1} episodes" if following else "Watching"
            self.set_status(f"{label} · {path.name} · Quit mpv to save progress")
        except OSError as error:
            self.set_status(f"Cannot open video · {error}")


    @work(group="video-progress")
    async def _observe_video(self, process):
        # Poll without blocking the UI or keeping the app alive on exit.
        while process.poll() is None:
            await asyncio.sleep(.5)
        if process.returncode:
            self.set_status(f"Video player exited with code {process.returncode}")
            return
        mode, previous = self._movie_mode, self._movie_items
        if mode == "episodes":
            rows = await _background(cinema.guide, MOVIE_DIR, self._series, self._episode_feed)
        elif mode in ("local", "resume"):
            rows = await _background(cinema.local_entries, MOVIE_DIR, mode == "resume")
        else:
            return
        if previous is not self._movie_items:
            return
        selected = self._selected_movie()
        self._movie_items = rows
        self._render_movies(self.query_one("#movie-input", Input).value)
        if selected and selected.path:
            for index, row in enumerate(self.movie_rows):
                if row.path == selected.path:
                    self.query_one("#movie-table", DataTable).move_cursor(row=index)
                    break

    async def _catalog_results(self, kind, query, fetch):
        table = self.query_one(f"#{kind}-table", DataTable)
        table.border_subtitle = "Searching…" if query else "Loading trending titles…"
        try:
            rows, source = await _background(fetch, query)
            setattr(self, kind + "_rows", rows)
            table.clear()
            table.add_rows(tuple(_cell(cell) for cell in row[:4]) for row in rows)
            table.border_subtitle = _cell(f"{len(rows)} titles · {source}")
        except Exception as exc:
            table.border_subtitle = _cell(f"Catalog error · {exc}")

    @work(group="mirrors", exclusive=True)
    async def check_mirrors(self):
        table = self.query_one("#mirror-table", DataTable)
        table.border_subtitle = "Checking services…"
        try:
            results = await _background(ping_all_mirrors)
            table.clear()
            for service, host, status, latency in results:
                color = "#62dfbc" if status == "ONLINE" else "#ff9685"
                table.add_row(service, _cell(host), Text(status, style=color), latency)
            online = sum(1 for r in results if r[2] == "ONLINE")
            table.border_subtitle = f"{online} of {len(results)} online"
        except Exception as e:
            table.border_subtitle = _cell(f"Check failed · {e}")

    def _request_target(self) -> None:
        self.workers.cancel_group(self, "load_url")

    def load_and_play_url(self, raw_input: str, append_only: bool = False):
        self._request_target()
        self._load_target(raw_input, append_only)

    @work(group="load_url")
    async def _load_target(self, raw_input: str, append_only: bool):
        self._begin_work("Finding tracks…")
        message = ""
        try:
            tracks = await _background(resolve_target, raw_input)
            if not tracks:
                message = "No playable tracks found. Check the link or connection."
            elif append_only and self.queue:
                self.queue.extend(tracks)
                self.refresh_queue_table()
                message = f"Queued {len(tracks)} tracks"
            else:
                self.replace_queue(tracks, from_target=True)
        except Exception as error:
            message = f"Could not load tracks: {error}"
        finally:
            self._end_work(message)

    def replace_queue(self, tracks: list[dict], *, from_target: bool = False, index: int = 0) -> None:
        if not from_target:
            self._request_target()
        self._cancel_radio()
        self.queue = tracks
        if not self.minimal_mode:
            self.query_one("#tabs", TabbedContent).active = "tab-np"
        self.play_queue_index(index)
        self._focus_results()

    def play_queue_index(self, idx: int, *, retry=False) -> None:
        if not 0 <= idx < len(self.queue):
            return
        self._play_token += 1
        self.mpv.stop()
        self.queue_idx = idx
        self._radio_waiting = False
        self.is_loading_track = True
        self.query_one("#np-thumb", Static).update(idle_artwork())
        self.query_one("#min-thumb", Static).update(mini_idle_artwork())
        self.query_one("#np-author", Static).update(self.queue[idx].get("author", ""))
        self.query_one("#np-tech", Static).update("Loading…")
        self.query_one("#np-time", Static).update("0:00 / —")
        self.query_one("#dock-title", Static).update(self.queue[idx]["title"])
        self.query_one("#dock-time", Static).update("Loading…")
        self.query_one("#dock-progress", Meter).update(total=0, progress=0)
        self.query_one("#min-progress", Meter).update(total=0, progress=0)
        self.query_one("#min-info", Static).update("Loading…")
        self.query_one("#np-progress", Meter).update(total=0, progress=0)
        self._active_track = None
        self._pending_first_frame = False
        self._last_min_lyric = None
        self._player_view = None
        self.is_playing_audio = False
        track = self.queue[idx].copy()
        self._pending_stream_retry = not retry and bool(track.get("webpage_url"))
        self.set_status(f"Loading {track['title']}…")
        self.query_one("#np-title", Static).update(track["title"])
        self.query_one("#min-title", Static).update(track["title"])
        self.query_one("#min-author", Static).update(track.get("author", ""))
        self.refresh_queue_table()
        self._load_track(self._play_token, track, self.settings.get("auto_save_music"), retry)

    @work(group="play_track", exclusive=True)
    async def _load_track(self, token: int, track: dict, auto_save: bool, retry=False):
        try:
            track = await asyncio.to_thread(lambda: SavedMusic().find(track))
            local = track.get("local_path")
            source_tag = "Offline"
            headers = None
            if local and Path(local).is_file():
                source = local
                track["local_path"] = local
                auto_save = False
                if track["title"] == "YouTube track":
                    track["title"] = Path(local).stem.rsplit(" [", 1)[0]
            else:
                url = track.get("webpage_url")
                if retry and url:
                    resolved = await _background(resolve_audio_stream, url, retry=True)
                else:
                    resolved = await _background(self._resolve_audio, url) if url else None
                if not resolved:
                    raise RuntimeError("No audio stream available")
                source = resolved.pop("stream_url")
                headers = resolved.pop("http_headers")
                track.update(resolved)
                track = await asyncio.to_thread(lambda: SavedMusic().find(track))
                if track.get("local_path"):
                    source, headers, auto_save = track["local_path"], None, False
                else:
                    source_tag = "Streaming + save" if self.settings["auto_save_music"] else "Streaming"
                    auto_save = self.settings["auto_save_music"]
            saved = await asyncio.to_thread(self._start_player, token, track, source, headers, auto_save)
            if saved:
                self.scan_library()
            if track.pop("_recording_unavailable", False):
                source_tag = "Streaming · Cannot write to Music"
            self._show_track(token, track, source_tag)
        except Exception as error:
            self._load_failed(token, str(error))

    def _start_player(self, token: int, track: dict, source: str, headers: dict | None, auto_save: bool) -> bool:
        with self._play_lock:
            if token != self._play_token:
                return False
            recording = auto_save and self.settings["auto_save_music"]
            partial = final = ""
            if recording:
                try:
                    partial, final = make_partial_record_path(track["title"], track["id"])
                except OSError:
                    # A protected or read-only Music folder must not block playback.
                    track["_recording_unavailable"] = True
            try:
                saved = self.mpv.play_source(source, token=token, partial_path=partial, final_path=final, headers=headers)
                if token != self._play_token:
                    self.mpv.stop()
                return saved
            except Exception:
                commit_partial_recording(partial, final, completed=False)
                raise

    def _load_failed(self, token: int, error: str) -> None:
        if token == self._play_token:
            self.is_loading_track = False
            self.mpv.stop()
            self._track_failed(error)

    def _show_track(self, token: int, track: dict, source: str) -> None:
        if token != self._play_token:
            return
        self.queue[self.queue_idx].update(track)
        self._active_track = track
        self._pending_first_frame = True
        self.is_loading_track = False
        self.current_source_tag = source
        self.query_one("#np-title", Static).update(track["title"])
        self.query_one("#dock-title", Static).update(track["title"])
        self.query_one("#np-author", Static).update(track["author"])
        self.query_one("#min-title", Static).update(track["title"])
        self.query_one("#min-author", Static).update(track["author"])
        self.query_one("#min-thumb", Static).update(mini_idle_artwork())
        self.refresh_queue_table()
        self._load_cover(token, track)

    @work(group="cover", exclusive=True)
    async def _load_cover(self, token: int, track: dict):
        from sawstream.artwork import render_covers

        if track.get("local_path"):
            art = await _background(local_cover, track)
            if token == self._play_token and art:
                track["art_path"] = art
        url = "" if track.get("local_path") else track.get("thumbnail", "")
        cover, compact = await _background(
            render_covers, url, track.get("offline_id") or track.get("id", ""),
            track.get("art_path") if track.get("local_path") else None,
        )
        if token == self._play_token and not track.get("local_path") and not track.get("art_path"):
            from urllib.parse import unquote, urlsplit

            art = cover_uri(track)
            if art.startswith("file:"):
                track["art_path"] = unquote(urlsplit(art).path)
        self._show_cover(token, cover, compact)

    def _show_cover(self, token: int, cover: Text, compact: Text) -> None:
        if token == self._play_token:
            self.query_one("#np-thumb", Static).update(cover)
            self.query_one("#min-thumb", Static).update(compact)

    @work(group="lyrics", exclusive=True)
    async def _load_lyrics(self, token: int, track: dict, tags: dict, duration_s: float):
        lower_tags = {k.lower(): v for k, v in (tags or {}).items()}
        title = lower_tags.get("title") or track.get("title") or ""
        artist = lower_tags.get("artist") or track.get("author") or ""
        album = lower_tags.get("album") or track.get("album") or ""
        try:
            path, payload = await _background(
                fetch_lyrics,
                track,
                title=title,
                artist=artist,
                album=album,
                duration_s=duration_s,
            )
        except Exception:
            return
        if token != self._play_token or not path or not payload:
            return
        if self._active_track is not None:
            self._active_track["lyrics_file"] = path
            self._active_track["lyrics_data"] = payload
            self._active_track["lyrics_source"] = payload.get("source") or ""
            self._active_track["lyrics_synced"] = bool(payload.get("synced"))
            self._active_track["lyrics_word_synced"] = bool(payload.get("word_synced"))
            self._active_track["lyrics_rev"] = int(self._active_track.get("lyrics_rev") or 0) + 1
            self._last_min_lyric = None

    def _desktop_volume(self, vol: int) -> None:
        delta = int(vol) - self.mpv.initial_volume
        new_vol = self.mpv.adjust_volume(delta)
        self.settings["volume"] = new_vol
        save_settings({**self.settings, "auto_save_music": self._saved_preference})

    def _nudge_lyrics(self, delta_ms: int) -> int:
        track = self._active_track
        if not track or not track.get("lyrics_file"):
            return 0
        updated = nudge_cached_offset(track["lyrics_file"], delta_ms)
        if not updated:
            return 0
        track["lyrics_data"] = updated
        track["lyrics_rev"] = int(track.get("lyrics_rev") or 0) + 1
        off = int(updated.get("offset_ms") or 0)
        self.set_status(f"Lyrics sync offset: {off:+d} ms")
        return off

    def action_lyrics_earlier(self) -> None:
        if not isinstance(self.focused, Input):
            self._nudge_lyrics(-100)

    def action_lyrics_later(self) -> None:
        if not isinstance(self.focused, Input):
            self._nudge_lyrics(100)

    @work(thread=True, group="scraper", exclusive=True)
    def run_scrape(self, raw: str, playlists_only: bool = True):
        self.scrape_cancel.clear()
        self.scrape_data = None
        self.scrape_rows = []
        self.scrape_filter = "ALL"

        def reset_tbl():
            self.query_one("#scrape-table", DataTable).clear()
            self._begin_work(f"SCRAPING {'PLAYLISTS' if playlists_only else 'FULL CHANNEL'}: {raw}...")

        self.call_from_thread(reset_tbl)
        msg = "SCRAPE FINISHED"
        try:
            def on_item(rec: dict):
                self.scrape_rows.append(rec)
                def add_row():
                    self.query_one("#scrape-table", DataTable).add_row(
                        rec["section"],
                        _cell(rec["playlist"] or "—"),
                        _cell(rec["title"]),
                        fmt_dur(rec["duration"]),
                    )
                self.call_from_thread(add_row)

            d = scrape_channel_full(
                raw,
                playlists_only=playlists_only,
                progress_cb=lambda m: self.call_from_thread(self.set_status, m),
                item_cb=on_item,
                cancel_event=self.scrape_cancel,
            )
            self.scrape_data = d
            msg = f"SCRAPED {d['channel_name']}: {d['playlist_count']} PLAYLISTS, {d['unique_video_count']} UNIQUE VIDEOS"
            if d["unique_video_count"] == 0:
                msg = f"NO PUBLIC ITEMS FOUND FOR '{raw}' (CHECK HANDLE / PLAYLIST PRIVACY)."
        except Exception as e:
            msg = f"SCRAPE ERROR: {e}"
        finally:
            self.call_from_thread(self._end_work, msg)

    @work(thread=True, group="archive", exclusive=True)
    def run_archive(self, audio: bool):
        if not self.scrape_data:
            self.call_from_thread(self.set_status, "SCAN A CHANNEL FIRST.")
            return
        self.scrape_cancel.clear()
        self.call_from_thread(self._begin_work, f"ARCHIVING {'MP3' if audio else 'MKV'}...")
        msg = "ARCHIVE DONE"
        try:
            dest, done, failed = archive_channel_media(
                self.scrape_data,
                audio_only=audio,
                progress_cb=lambda m: self.call_from_thread(self.set_status, m),
                cancel_event=self.scrape_cancel,
            )
            self.call_from_thread(self.scan_library)
            msg = f"ARCHIVED {done} FILES ({failed} ERRORS) -> {dest}"
        except Exception as e:
            msg = f"ARCHIVE ERROR: {e}"
        finally:
            self.call_from_thread(self._end_work, msg)

    @work(thread=True)
    def download_in_background(self, url: str, audio_only: bool):
        self.call_from_thread(self._begin_work, f"Downloading {'MP3' if audio_only else 'MP4'}…")
        try:
            dest = download(url, audio_only)
            self.call_from_thread(self.scan_library)
            message = f"Saved to {dest}"
        except Exception as error:
            message = f"Download failed: {error}"
        self.call_from_thread(self._end_work, message)

    def spawn_detached_video(self, url: str, title: str = "") -> None:
        try:
            self._open_video(url, title)
        except OSError as exc:
            self.set_status(f"Could not launch video · {exc} · Run sawstream --doctor")

    def _open_video(self, url: str, title: str) -> None:
        url = normalize_url(url)
        vid_id = extract_vid_id(url)
        local_vid = find_offline_file(VIDEO_DIR, vid_id=vid_id) if vid_id else None
        if local_vid:
            subprocess.Popen(["mpv.exe" if os.name == "nt" else "mpv", "--no-terminal", "--really-quiet", local_vid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.set_status(f"[OFFLINE VIDEO] {Path(local_vid).name}")
            return

        from sawstream.cli import ytdlp_hook

        cmd = ["mpv.exe" if os.name == "nt" else "mpv", "--no-terminal", "--really-quiet", ytdlp_hook()]
        if self.settings.get("auto_save_video") and vid_id:
            VIDEO_DIR.mkdir(parents=True, exist_ok=True)
            out_path = str(VIDEO_DIR / f"{sanitize_filename(title or vid_id)} [{vid_id}].mkv")
            cmd.append(f"--stream-record={out_path}")
            self.set_status(f"WATCHING + SAVING -> ~/Downloads/{Path(out_path).name}")
        else:
            self.set_status(f"OPENING VIDEO WINDOW: {(title or url)[:48]}")
        cmd.append(url)
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _where_to_watch(self, title: str) -> None:
        region = os.getenv("SAWSTREAM_REGION", "us").lower()
        if not re.fullmatch("[a-z]{2}", region):
            region = "us"
        self.open_url(f"https://www.justwatch.com/{region}/search?" + urlencode({"q": title}))
        self.set_status(f"Opening JustWatch ({region.upper()}) · {title}")

    def _run_helper(self, cmd, folder):
        try:
            with self.suspend():
                result = subprocess.run(cmd, cwd=str(folder))
        except (OSError, KeyboardInterrupt):
            self.set_status("Player unavailable or interrupted · Try WHERE TO WATCH")
        else:
            self.set_status("Player closed · Try WHERE TO WATCH for other providers" if not result.returncode
                            else "Player exited unsuccessfully · Try WHERE TO WATCH")
        self.scan_library()

    def launch_anime(self, title: str, dub: bool = False) -> None:
        local = find_offline_file(ANIME_DIR, exact_title=title)
        if local:
            subprocess.Popen(["mpv.exe" if os.name == "nt" else "mpv", "--no-terminal", "--really-quiet", local], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.set_status(f"[OFFLINE ANIME] {Path(local).name}")
            return
        ANIME_DIR.mkdir(parents=True, exist_ok=True)
        helper = shutil.which("ani-cli")
        if not helper:
            self.set_status("Install ani-cli or choose WHERE TO WATCH")
            return
        cmd = [helper]
        if dub:
            cmd.append("--dub")
        if self.settings.get("auto_save_anime"):
            cmd.append("-d")
        # ani-cli treats a leading hyphen as a command-line option.
        cmd.append(" " + title if title.startswith("-") else title)
        self._run_helper(cmd, ANIME_DIR)

    def launch_movie(self, title: str | None, *, checked=False) -> None:
        if title and not checked:
            local = cinema.match_local(MOVIE_DIR, title)
            if local:
                self._play_movie_file(local)
                return
        helper = shutil.which("lobster")
        if not helper:
            if title:
                self._where_to_watch(title)
            else:
                self.set_status("Lobster history requires lobster · Use Continue for local files")
            return
        try:
            MOVIE_DIR.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.set_status(f"Movie folder unavailable · {error}")
            return
        cmd = cinema.helper_args(helper, title, self.settings["movie_quality"],
                                 self.settings["movie_subs"], self.settings.get("auto_save_movies"))
        self._run_helper(cmd, MOVIE_DIR)

    # --- ACTIONS ---
    def action_switch_tab(self, tab_id: str) -> None:
        if isinstance(self.focused, Input):
            return
        if self.minimal_mode:
            self._apply_minimal_mode(False, restore_focus=False)
        self.query_one("#tabs", TabbedContent).active = tab_id

    def action_toggle_pause(self) -> None:
        if not isinstance(self.focused, Input):
            self._desktop_pause()

    def _desktop_pause(self) -> None:
        if self.is_loading_track:
            return
        state = self.mpv.snapshot_state()
        if 0 <= self.queue_idx < len(self.queue) and state.get("phase") not in {"loading", "playing"}:
            self.play_queue_index(self.queue_idx)
        elif not self.queue:
            self.set_status("Choose a track or start My Radio.")
        else:
            self.mpv.toggle_pause()

    def action_toggle_mute(self) -> None:
        if not isinstance(self.focused, Input):
            self.mpv.toggle_mute()

    def action_next_track(self, *, from_desktop: bool = False) -> None:
        if not from_desktop and isinstance(self.focused, Input):
            return
        if self.queue_idx + 1 < len(self.queue):
            self.play_queue_index(self.queue_idx + 1)
        elif self.queue and self.settings["repeat_mode"] == "ALL" and not self._radio_active:
            self.play_queue_index(0)
        elif self._radio_active and self._radio_loading:
            self.set_status("Finding more radio tracks…")

    def action_prev_track(self, *, from_desktop: bool = False) -> None:
        if (from_desktop or not isinstance(self.focused, Input)) and self.queue_idx > 0:
            self.play_queue_index(self.queue_idx - 1)
        elif (from_desktop or not isinstance(self.focused, Input)) and self.queue and self.settings["repeat_mode"] == "ALL" and not self._radio_active:
            self.play_queue_index(len(self.queue) - 1)

    def action_seek_back(self) -> None:
        if not isinstance(self.focused, Input):
            self.mpv.seek(-10)

    def action_seek_fwd(self) -> None:
        if not isinstance(self.focused, Input):
            self.mpv.seek(10)

    def action_seek_back_minimal(self) -> None:
        if self.minimal_mode and not isinstance(self.focused, Input):
            self.mpv.seek(-10)

    def action_seek_fwd_minimal(self) -> None:
        if self.minimal_mode and not isinstance(self.focused, Input):
            self.mpv.seek(10)

    def action_vol_down(self) -> None:
        if not isinstance(self.focused, Input):
            self.settings["volume"] = self.mpv.adjust_volume(-5)
            save_settings({**self.settings, "auto_save_music": self._saved_preference})

    def action_vol_up(self) -> None:
        if not isinstance(self.focused, Input):
            self.settings["volume"] = self.mpv.adjust_volume(5)
            save_settings({**self.settings, "auto_save_music": self._saved_preference})

    def action_cycle_repeat(self) -> None:
        if isinstance(self.focused, Input):
            return
        modes = ["OFF", "ALL", "ONE"]
        nxt = modes[(modes.index(self.settings.get("repeat_mode", "OFF")) + 1) % len(modes)]
        self.settings["repeat_mode"] = nxt
        save_settings({**self.settings, "auto_save_music": self._saved_preference})
        lbl = self._rep_lbl()
        self.query_one("#ctl-repeat", Button).label = lbl
        self.set_status(f"REPEAT: {nxt}")

    def action_shuffle_queue(self) -> None:
        if isinstance(self.focused, Input) or len(self.queue) <= 1:
            return
        current = self.queue[self.queue_idx] if 0 <= self.queue_idx < len(self.queue) else None
        rest = [x for i, x in enumerate(self.queue) if i != self.queue_idx]
        random.shuffle(rest)
        self.queue = ([current] + rest) if current else rest
        self.queue_idx = 0 if current else -1
        self.refresh_queue_table()
        self.set_status(f"QUEUE SHUFFLED ({len(self.queue)} TRACKS).")

    def action_favorite_current(self) -> None:
        if isinstance(self.focused, Input):
            return
        if not self.queue:
            self._open_favorites()
            return
        if 0 <= self.queue_idx < len(self.queue):
            added = toggle_favorite(self.queue[self.queue_idx])
            self.set_status(f"{'FAVORITED' if added else 'UNFAVORITED'}: {self.queue[self.queue_idx]['title'][:45]}")

    def _open_favorites(self):
        favorites = load_favorites()
        if favorites:
            self.replace_queue(favorites)
        else:
            self.set_status("No favorites yet · Press f while playing to add one")

    def action_toggle_save(self, key: str) -> None:
        if isinstance(self.focused, Input):
            return
        self.settings[key] = not self.settings.get(key, False)
        if key == "auto_save_music":
            self._saved_preference = self.settings[key]
        save_settings({**self.settings, "auto_save_music": self._saved_preference})
        btn_map = {
            "auto_save_music": ("#ctl-save-music", "SAVE", "~/Music"),
            "auto_save_video": ("#ctl-save-video", "SAVE VID", "~/Downloads"),
            "auto_save_anime": ("#ctl-save-anime", "SAVE ANIME", "~/Videos/Anime"),
            "auto_save_movies": ("#ctl-save-movies", "SAVE MOVIE", "~/Videos/Movies"),
        }
        bid, prefix, folder = btn_map[key]
        if key == "auto_save_music":
            self.query_one("#m-save", Button).label = self._lbl(key, prefix)
            if not self.settings[key]:
                self.run_worker(self.mpv.cancel_recording, thread=True)
                if self.current_source_tag == "Streaming + save":
                    self.current_source_tag = "Streaming"
        btn = self.query_one(bid, Button)
        btn.label = self._lbl(key, prefix)
        btn.add_class("on") if self.settings[key] else btn.remove_class("on")
        if key == "auto_save_music":
            self.set_status(f"Save music on from the next stream · {folder}" if self.settings[key] else "Save music off")
        else:
            self.set_status(f"{prefix}: {'ON -> ' + folder if self.settings[key] else 'OFF'}")

    def load_offline_music(self) -> None:
        tracks = [it for it in scan_offline_library() if it["kind"] == "MUSIC"]
        if not tracks:
            self.set_status("NO OFFLINE SONGS IN ~/Music YET.")
            return
        self.replace_queue(tracks)

    def _selected_media(self, *, music: bool) -> tuple[str, str]:
        prefix, rows = ("music", self.music_rows) if music else ("yt", self.yt_rows)
        pasted = self.query_one(f"#{prefix}-input", Input).value.strip()
        if is_url(pasted):
            return pasted, normalize_url(pasted)
        row = self.query_one(f"#{prefix}-table", DataTable).cursor_row
        if 0 <= row < len(rows):
            title, _, _, url = rows[row]
            return title, url
        return "", ""

    def _play_feed_row(self, row: tuple, *, append: bool = False) -> None:
        title, author, _, url = row
        video_id = extract_vid_id(url)
        if not video_id:
            self.load_and_play_url(url, append_only=append)
            return
        track = track_from_video(video_id, title, author, webpage_url=url)
        if append and self.queue:
            self.queue.append(track)
            self.refresh_queue_table()
            self.set_status(f"Queued {title}")
        else:
            self.replace_queue([track])

    def _play_offline_item(self, item: dict) -> None:
        if item["kind"] == "MOVIE":
            self._play_movie_file(Path(item["local_path"]))
        elif item["kind"] == "MUSIC":
            self.replace_queue([item])
        else:
            subprocess.Popen(["mpv.exe" if os.name == "nt" else "mpv", "--no-terminal", "--really-quiet", item["local_path"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.set_status(f"[OFFLINE {item['kind']}] {item['title'][:50]}")

    # --- INPUTS ---
    @on(Input.Submitted, "#home-input")
    def on_home_submit(self, event: Input.Submitted):
        value = event.value.strip()
        if not value:
            return
        self.set_focus(None)
        event.input.value = ""
        if is_url(value) or value.startswith(("/", "~", "file:", "./")) or Path(value).suffix.lower() in AUDIO_EXTS:
            self.load_and_play_url(value)
        else:
            self.query_one("#music-input", Input).value = value
            self._loaded_tabs.add("tab-music")
            self.action_switch_tab("tab-music")
            self.load_music(value)
            self.query_one("#music-table").focus()

    @on(Input.Submitted, "#min-quick")
    def on_min_quick_submit(self, event: Input.Submitted):
        val = event.value.strip()
        inp = self.query_one("#min-quick", Input)
        inp.value = ""
        self.set_focus(None)
        if val:
            self.load_and_play_url(val)

    @on(Input.Submitted, "#yt-input")
    def on_yt_submit(self, event: Input.Submitted):
        self.load_yt(event.value.strip())
        self._focus_results()

    @on(Input.Submitted, "#music-input")
    def on_music_submit(self, event: Input.Submitted):
        val = event.value.strip()
        self.load_and_play_url(val) if is_url(val) else self.load_music(val)
        self._focus_results()

    @on(Input.Submitted, "#anime-input")
    def on_anime_submit(self, event: Input.Submitted):
        self.load_anime(event.value.strip())
        self._focus_results()

    @on(Input.Submitted, "#movie-input")
    def on_movie_submit(self, event: Input.Submitted):
        self._search_movies(event.value.strip())
        self._focus_results()

    @on(Input.Submitted, "#scrape-input")
    def on_scrape_submit(self, event: Input.Submitted):
        val = event.value.strip()
        if val:
            self.run_scrape(val, playlists_only=True)
            self._focus_results()

    @on(Input.Submitted, "#offline-filter")
    def on_offline_submit(self):
        self._focus_results()

    @on(Input.Changed, "#offline-filter")
    def on_offline_filter(self, event: Input.Changed):
        self.refresh_offline_table(event.value)

    # --- BUTTONS ---
    @on(Button.Pressed)
    def on_button(self, event: Button.Pressed):
        bid = event.button.id
        # Always unfocus buttons in minimal mode so Space/n/p/b hotkeys stay live!
        if self.minimal_mode:
            self.set_focus(None)
        elif bid in {"ctl-pause", "ctl-prev", "ctl-next", "ctl-save-music", "ctl-repeat",
                     "vol-up", "vol-mute", "vol-down", "ctl-fav", "dock-pause", "dock-next"}:
            self._focus_results()

        if bid == "dock-back":
            self.action_current_track()
        elif bid == "home-queue":
            self.action_restore_queue()
        elif bid == "q-save":
            self.action_save_queue()
        elif bid == "vol-down":
            self.action_vol_down()
        elif bid == "vol-up":
            self.action_vol_up()
        elif bid == "vol-mute":
            self.action_toggle_mute()
        elif bid == "home-offline":
            self.action_switch_tab("tab-offline")
        elif bid in ("home-radio", "ctl-radio", "m-radio", "music-radio"):
            self.action_radio()
        elif bid in ("ctl-pause", "m-pause", "dock-pause"):
            self.action_toggle_pause()
        elif bid in ("ctl-next", "m-next", "dock-next"):
            self.action_next_track()
        elif bid in ("ctl-prev", "m-prev"):
            self.action_prev_track()
        elif bid == "ctl-repeat":
            self.action_cycle_repeat()
        elif bid == "q-shuffle":
            self.action_shuffle_queue()
        elif bid in ("ctl-fav", "m-fav"):
            self.action_favorite_current()
        elif bid == "m-vis":
            self._visualizer_enabled = not self._visualizer_enabled
            self._refresh_visualizer()
            self.query_one("#m-vis", Button).label = self._vis_lbl() if self._visualizer_enabled else "Visuals"
        elif bid == "m-full":
            self._apply_minimal_mode(False)
        elif bid == "ctl-minimal":
            self._apply_minimal_mode(True)
        elif bid in ("ctl-save-music", "m-save"):
            self.action_toggle_save("auto_save_music")
        elif bid == "ctl-save-video":
            self.action_toggle_save("auto_save_video")
        elif bid == "ctl-save-anime":
            self.action_toggle_save("auto_save_anime")
        elif bid == "ctl-save-movies":
            self.action_toggle_save("auto_save_movies")
        elif bid in ("q-favs", "home-favs"):
            self._open_favorites()
        elif bid == "q-del":
            t = self.query_one("#queue-table", DataTable)
            if self.queue and 0 <= t.cursor_row < len(self.queue):
                idx = t.cursor_row
                self.queue.pop(idx)
                if idx == self.queue_idx:
                    self._reset_selection(idx)
                else:
                    if idx < self.queue_idx:
                        self.queue_idx -= 1
                    self.refresh_queue_table()
        elif bid == "q-clear":
            self.queue = []
            self._reset_selection()
        elif bid == "yt-search":
            self.load_yt(self.query_one("#yt-input", Input).value.strip())
        elif bid == "yt-home":
            self.query_one("#yt-input", Input).value = ""
            self.load_yt("")
        elif bid in ("yt-play-audio", "yt-play-win", "yt-dl"):
            title, url = self._selected_media(music=False)
            if not url:
                self.set_status("SELECT A VIDEO OR PASTE A URL FIRST.")
                return
            if bid == "yt-play-audio": self.load_and_play_url(url)
            elif bid == "yt-play-win": self.spawn_detached_video(url, title=title)
            elif bid == "yt-dl": self.download_in_background(url, audio_only=False)
        elif bid == "music-search":
            val = self.query_one("#music-input", Input).value.strip()
            self.load_and_play_url(val) if is_url(val) else self.load_music(val)
        elif bid == "music-home":
            self.query_one("#music-input", Input).value = ""
            self.load_music("")
        elif bid in ("music-offline", "offline-play-all"):
            self.load_offline_music()
        elif bid in ("music-play", "music-queue", "music-dl"):
            _, url = self._selected_media(music=True)
            if not url:
                self.set_status("Select a track or paste a URL.")
            elif bid == "music-dl":
                self.download_in_background(url, audio_only=True)
            elif is_url(self.query_one("#music-input", Input).value.strip()):
                self.load_and_play_url(url, append_only=bid == "music-queue")
            else:
                row = self.query_one("#music-table", DataTable).cursor_row
                self._play_feed_row(self.music_rows[row], append=bid == "music-queue")
        elif bid and bid.startswith("movie-"):
            self._movie_action(bid[6:])
        elif bid == "anime-where":
            kind = "anime"
            rows = self.anime_rows
            index = self.query_one(f"#{kind}-table", DataTable).cursor_row
            title = rows[index][4] if 0 <= index < len(rows) else self.query_one(f"#{kind}-input", Input).value.strip()
            if title:
                self._where_to_watch(title)
            else:
                self.set_status("Search for a title first")
        elif bid == "anime-search":
            self.load_anime(self.query_one("#anime-input", Input).value.strip())
        elif bid == "anime-home":
            self.query_one("#anime-input", Input).value = ""
            self.load_anime("")
        elif bid in ("anime-sub", "anime-dub"):
            t = self.query_one("#anime-table", DataTable)
            if self.anime_rows and t.cursor_row < len(self.anime_rows):
                self.launch_anime(self.anime_rows[t.cursor_row][4], dub=(bid == "anime-dub"))
        elif bid == "offline-rescan":
            self.scan_library()
        elif bid == "offline-play":
            t = self.query_one("#offline-table", DataTable)
            if self.offline_rows and t.cursor_row < len(self.offline_rows):
                self._play_offline_item(self.offline_rows[t.cursor_row])
        elif bid == "offline-delete":
            t = self.query_one("#offline-table", DataTable)
            if self.offline_rows and t.cursor_row < len(self.offline_rows):
                item = self.offline_rows[t.cursor_row]
                path = item["local_path"]

                def trash(confirmed):
                    if confirmed:
                        try:
                            send2trash(path)
                            self.scan_library()
                            self.set_status(f"Moved to Trash: {Path(path).name}")
                        except OSError as exc:
                            self.set_status(f"Could not move to Trash: {exc}")

                self.push_screen(Dialog("Move this file to Trash?", path, "Move to Trash"), trash)
        elif bid in ("scrape-pl", "scrape-full"):
            v = self.query_one("#scrape-input", Input).value.strip()
            if v:
                self.run_scrape(v, playlists_only=(bid == "scrape-pl"))
        elif bid == "scrape-stop":
            self.scrape_cancel.set()
            self.set_status("STOPPING SCRAPE...")
        elif bid in ("sf-all", "sf-playlists", "sf-videos", "sf-shorts"):
            self.scrape_filter = bid.split("-", 1)[1].upper()
            self.refresh_scrape_table()
            self.set_status(f"FILTER: {self.scrape_filter} ({len(self.scrape_rows)} ITEMS)")
        elif bid == "scrape-queue" and self.scrape_rows:
            self.replace_queue([dict(x) for x in self.scrape_rows])
        elif bid == "scrape-watch":
            t = self.query_one("#scrape-table", DataTable)
            if self.scrape_rows and 0 <= t.cursor_row < len(self.scrape_rows):
                r = self.scrape_rows[t.cursor_row]
                self.spawn_detached_video(r["webpage_url"], title=r["title"])
        elif bid == "scrape-export" and self.scrape_data:
            self.set_status(f"EXPORTED -> {export_channel_scrape(self.scrape_data)}")
        elif bid == "scrape-mp3":
            self.run_archive(True)
        elif bid == "scrape-mkv":
            self.run_archive(False)
        elif bid == "mirror-check":
            self.check_mirrors()

    @on(DataTable.RowSelected)
    def on_row_selected(self, event: DataTable.RowSelected):
        tid, idx = event.data_table.id, event.cursor_row
        if tid == "queue-table" and not self.queue and 0 <= idx < len(self._home_tracks):
            self.replace_queue([self._home_tracks[idx].copy()])
        elif tid == "queue-table" and idx < len(self.queue):
            self.play_queue_index(idx)
        elif tid == "yt-table" and idx < len(self.yt_rows):
            title, _, _, url = self.yt_rows[idx]
            self.spawn_detached_video(url, title=title)
        elif tid == "music-table" and idx < len(self.music_rows):
            self._play_feed_row(self.music_rows[idx])
        elif tid == "anime-table" and idx < len(self.anime_rows):
            self.launch_anime(self.anime_rows[idx][4])
        elif tid == "movie-table" and idx < len(self.movie_rows):
            self._movie_action("stream")
        elif tid == "offline-table" and idx < len(self.offline_rows):
            self._play_offline_item(self.offline_rows[idx])
        elif tid == "scrape-table" and idx < len(self.scrape_rows):
            self.replace_queue([dict(self.scrape_rows[idx])])
