"""Audio-only terminal playback using the same engine as the deck."""

import asyncio
import os
import sys
if os.name == "nt":
    import msvcrt
else:
    import termios
    import tty

from sawstream.background import background
from sawstream.desktop import DesktopPlayer, cover_uri, prepare_cover
from sawstream.engine import HeadlessMPV
from sawstream.library import SavedMusic
from sawstream.lite_display import LiteDisplay
from sawstream.lyrics import fetch_lyrics, nudge_cached_offset
from sawstream.music import choose_station, radio_tracks, unique_tracks
from sawstream.storage import load_settings, make_partial_record_path, record_history, save_settings
from sawstream.targets import resolve_target


async def play_lite(target: str, radio: bool, save: bool | None) -> int:
    settings = load_settings()
    auto_save = settings["auto_save_music"] if save is None else save
    player = HeadlessMPV(initial_volume=settings["volume"])
    action = asyncio.Queue()
    current_track_ref: list[dict | None] = [None]

    def nudge_lite_lyrics(delta_ms: int) -> int:
        tr = current_track_ref[0]
        if not tr or not tr.get("lyrics_file"):
            return 0
        updated = nudge_cached_offset(tr["lyrics_file"], delta_ms)
        if not updated:
            return 0
        tr["lyrics_data"] = updated
        tr["lyrics_rev"] = int(tr.get("lyrics_rev") or 0) + 1
        off = int(updated.get("offset_ms") or 0)
        display.message(f"Lyrics sync: {off:+d} ms")
        return off

    desktop = DesktopPlayer({
        **{key: lambda key=key: action.put_nowait(key) for key in ("pause", "next", "previous", "stop")},
        "volume": lambda vol: action.put_nowait(("volume", vol)),
        "seek": lambda secs: action.put_nowait(("seek_rel", secs)),
        "set_position": lambda secs: action.put_nowait(("seek_abs", secs)),
        "position": player.live_position_us,
        "nudge_lyrics": nudge_lite_lyrics,
    })
    loop = asyncio.get_running_loop()
    fd = sys.stdin.fileno() if sys.stdin.isatty() else None
    terminal = termios.tcgetattr(fd) if fd is not None and os.name != "nt" else None
    keyboard = None
    status = 0
    display = LiteDisplay()

    async def poll_console():
        arrows = {"K": b"[", "M": b"]", "H": b"+", "P": b"-"}
        while True:
            if msvcrt.kbhit():
                key = msvcrt.getwch()
                read_key(arrows.get(msvcrt.getwch(), b"?") if key in ("\0", "\xe0") else key.encode())
            await asyncio.sleep(.03)

    def read_key(chunk=None):
        if chunk is None:
            chunk = os.read(fd, 8)
        if not chunk:
            loop.remove_reader(fd)
            return
        if chunk.startswith(b"\x1b["):
            command = {b"\x1b[D": "back", b"\x1b[C": "forward",
                       b"\x1b[A": "vol_up", b"\x1b[B": "vol_down"}.get(chunk[:3])
        else:
            command = {b"q": "stop", b"\x04": "stop", b" ": "pause", b">": "next", b"n": "next",
                       b"<": "previous", b"p": "previous", b"s": "save", b"m": "mute",
                       b"[": "back", b"]": "forward", b"+": "vol_up", b"=": "vol_up",
                       b"-": "vol_down", b",": "sync_down", b".": "sync_up"}.get(chunk[:1])
        if command:
            action.put_nowait(command)

    async def toggle_save():
        nonlocal auto_save
        auto_save = not auto_save
        settings["auto_save_music"] = auto_save
        save_settings(settings)
        if not auto_save:
            player.cancel_recording()
        display.message("Save music starts with the next stream" if auto_save else "Save music off")

    async def wait_for(task):
        while not task.done():
            display.render(auto_save=auto_save)
            try:
                command = await asyncio.wait_for(action.get(), .25)
            except asyncio.TimeoutError:
                continue
            if command in ("stop", "next", "previous"):
                task.cancel()
                return None, command
            if command == "save":
                await toggle_save()
        return task.result(), ""

    try:
        if fd is not None and os.name == "nt":
            keyboard = asyncio.create_task(poll_console())
        elif fd is not None:
            tty.setcbreak(fd)
            loop.add_reader(fd, read_key)
        display.open()
        await desktop.connect()
        recommendations = None
        fallback = []
        if radio or not target:
            seed, fallback = choose_station(set())
            tracks = [seed]
            display.message(f"Shuffling radio for {seed['title']}…")
            recommendations = asyncio.create_task(background(radio_tracks, seed))
        else:
            tracks, command = await wait_for(asyncio.create_task(background(resolve_target, target)))
            if command == "stop":
                return 0
        if not tracks:
            raise RuntimeError("No playable tracks found.")
        index = token = 0
        played = False
        retry_index = None
        while index < len(tracks):
            retry = index == retry_index
            retry_index = None
            track = SavedMusic().find(tracks[index])
            source = track.get("local_path")
            headers = None
            if not source:
                from sawstream.mirrors import resolve_audio_stream

                display.message(f"Loading {track['title']}…")
                try:
                    resolved, command = await wait_for(asyncio.create_task(background(resolve_audio_stream, track["webpage_url"], retry=retry)))
                    if command == "stop":
                        return 0
                    if command == "previous":
                        index = max(0, index - 1)
                        continue
                    if command == "next":
                        resolved = None
                    if resolved:
                        source = resolved.pop("stream_url")
                        headers = resolved.pop("http_headers")
                        track.update(resolved)
                        track = SavedMusic().find(track)
                        if track.get("local_path"):
                            source, headers = track["local_path"], None
                except Exception as error:
                    display.message(f"Playback failed: {error}")
            if source:
                token += 1
                partial = final = ""
                if auto_save and not track.get("local_path"):
                    try:
                        partial, final = make_partial_record_path(track["title"], track["id"])
                    except OSError:
                        display.message("Cannot write to Music. Playing without recording.")
                player.play_source(source, token=token, partial_path=partial, final_path=final, headers=headers)
                announced = False
                artwork = None
                lyrics_task = None
                current_track_ref[0] = track
                if not cover_uri(track).startswith("file:"):
                    artwork = asyncio.create_task(background(prepare_cover, track))
                while True:
                    if artwork and artwork.done():
                        if path := artwork.result():
                            track["art_path"] = path
                        artwork = None
                    if lyrics_task and lyrics_task.done():
                        try:
                            lpath, ldata = lyrics_task.result()
                            if lpath and ldata:
                                track["lyrics_file"] = lpath
                                track["lyrics_data"] = ldata
                                track["lyrics_source"] = ldata.get("source") or ""
                                track["lyrics_synced"] = bool(ldata.get("synced"))
                                track["lyrics_word_synced"] = bool(ldata.get("word_synced"))
                                track["lyrics_rev"] = int(track.get("lyrics_rev") or 0) + 1
                        except Exception:
                            pass
                        lyrics_task = None
                    if recommendations and recommendations.done():
                        tracks = unique_tracks([*tracks, *(recommendations.result() or fallback)])
                        recommendations = None
                    state = player.snapshot_state()
                    desktop.publish(track, state, next_track=index + 1 < len(tracks) or recommendations is not None,
                                    previous=index > 0)
                    phase = state.get("phase")
                    display.render(auto_save=auto_save, track=track, state=state, index=index, count=len(tracks))
                    if phase == "playing" and not announced:
                        announced = played = True
                        tags = {k.lower(): v for k, v in (state.get("tags") or {}).items()}
                        lyrics_task = asyncio.create_task(background(
                            fetch_lyrics,
                            track,
                            title=tags.get("title") or track.get("title") or "",
                            artist=tags.get("artist") or track.get("author") or "",
                            album=tags.get("album") or track.get("album") or "",
                            duration_s=float(state.get("dur") or track.get("duration") or 0),
                        ))
                        artist = track.get("author")
                        title = f"{artist} — {track['title']}" if artist and artist != "Local File" else track["title"]
                        if display.panel:
                            display.notice = ""
                        else:
                            display.message(f"{'Offline' if track.get('local_path') else 'Streaming'} · {title}")
                        try:
                            record_history(track)
                        except OSError:
                            pass
                    if phase == "eof":
                        if player.finalize_recording():
                            display.message(f"Saved {track['title']}")
                        break
                    if phase == "error":
                        if not retry and not announced and not track.get("local_path"):
                            player.finalize_recording()
                            retry_index = index
                            break
                        display.message(f"Playback failed: {state.get('error')}")
                        break
                    try:
                        command = await asyncio.wait_for(action.get(), .25)
                    except asyncio.TimeoutError:
                        continue
                    if command == "stop":
                        return 0
                    if command == "next" and (index + 1 < len(tracks) or recommendations):
                        player.stop()
                        break
                    if command == "previous" and index > 0:
                        player.stop()
                        index -= 2
                        break
                    if command == "pause":
                        player.toggle_pause()
                    elif command == "save":
                        await toggle_save()
                    elif command == "mute":
                        player.toggle_mute()
                    elif command in ("vol_up", "vol_down"):
                        vol = player.adjust_volume(5 if command == "vol_up" else -5)
                        settings["volume"] = vol
                        save_settings(settings)
                    elif isinstance(command, tuple) and command[0] == "volume":
                        delta = command[1] - player.initial_volume
                        vol = player.adjust_volume(delta)
                        settings["volume"] = vol
                        save_settings(settings)
                    elif isinstance(command, tuple) and command[0] == "seek_rel":
                        player.seek(command[1])
                    elif isinstance(command, tuple) and command[0] == "seek_abs":
                        player.seek_absolute(command[1])
                    elif command == "sync_down":
                        nudge_lite_lyrics(-100)
                    elif command == "sync_up":
                        nudge_lite_lyrics(100)
                    elif command in ("back", "forward"):
                        player.seek(-10 if command == "back" else 10)
            else:
                status = 1
            if retry_index is not None:
                continue
            index += 1
            if index >= len(tracks) and recommendations:
                additions, command = await wait_for(recommendations)
                if command == "stop":
                    return 0
                tracks = unique_tracks([*tracks, *(additions or fallback)])
                recommendations = None
        return 0 if played else status or 1
    finally:
        display.close()
        if keyboard:
            keyboard.cancel()
        elif fd is not None:
            loop.remove_reader(fd)
            termios.tcsetattr(fd, termios.TCSADRAIN, terminal)
        try:
            await desktop.disconnect()
        finally:
            player.shutdown()
