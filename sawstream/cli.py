"""Entry points for SawStream and its audio-only terminal mode."""

import argparse
import asyncio
import os
import shutil
import sys
from pathlib import Path

from sawstream import __version__


def ytdlp_hook() -> str:
    bundled = Path(sys.executable).parent / ("yt-dlp.exe" if sys.platform == "win32" else "yt-dlp")
    path = bundled if bundled.is_file() else (shutil.which("yt-dlp") or "yt-dlp")
    return f"--script-opts=ytdl_hook-ytdl_path={path}"


def main() -> None:
    if os.name == "nt":
        from sawstream.wintools import configure
        configure()
    runtime = Path(sys.prefix).parent / "runtime/node_modules/.bin"
    if runtime.is_dir():
        os.environ["PATH"] = str(runtime) + os.pathsep + os.environ.get("PATH", "")
    command = Path(sys.argv[0]).name
    parser = argparse.ArgumentParser(
        prog="yt" if command == "__main__.py" else command,
        description="SawStream terminal media player",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--doctor", action="store_true", help="Check playback and optional tools")
    modes.add_argument("-m", "--minimal", action="store_true", help="Open the compact player")
    modes.add_argument("-l", "--lite", action="store_true", help="Use the audio-only terminal player. Defaults to My Radio.")
    modes.add_argument("--download", choices=["mp3", "mp4"], help="Download a URL and exit")
    modes.add_argument("--add-playlist", metavar="URL", nargs="+", help="Add one or more playlist URLs to influence My Radio")
    modes.add_argument("--playlists", action="store_true", help="List saved radio playlists")
    modes.add_argument("--remove-playlist", metavar="INDEX_OR_URL", help="Remove a saved radio playlist")
    modes.add_argument("--refresh-playlists", action="store_true", help="Re-sync all saved radio playlists")
    parser.add_argument("--save", action=argparse.BooleanOptionalAction, default=None, help="Set save-while-playing for this session")
    parser.add_argument("--radio", action="store_true", help="Start My Radio on launch")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("target", nargs="*", help="Song, URL, local audio file, or radio")
    args = parser.parse_args()
    if args.doctor:
        print(f"SawStream {__version__}  /  Python {sys.version.split()[0]}  /  {sys.platform}")
        print(f"Python: {sys.executable}  /  App: {__file__}")
        for tool, feature in (("mpv", "playback"), ("ffmpeg", "conversion"), ("ffprobe", "media inspection"),
                              ("deno", "YouTube"), ("ani-cli", "anime"), ("lobster", "movies"),
                              ("parec", "PulseAudio"), ("pw-cat", "PipeWire")):
            exe = "mpv.exe" if os.name == "nt" and tool == "mpv" else tool
            print(f"{tool:10} {feature:18} {shutil.which(exe) or 'missing'}")
        if not shutil.which("mpv.exe" if os.name == "nt" else "mpv"):
            parser.exit(1, "Install mpv and reopen the terminal for playback.\n")
        return
    if args.add_playlist or args.playlists or args.remove_playlist or args.refresh_playlists:
        from sawstream.music import add_radio_playlist, refresh_radio_playlists, remove_radio_playlist
        from sawstream.storage import load_radio_playlists

        try:
            if args.add_playlist:
                for url in args.add_playlist:
                    entry = add_radio_playlist(url)
                    print(f"Added \"{entry['title']}\" ({len(entry['tracks'])} tracks) to My Radio.")
            elif args.playlists:
                items = load_radio_playlists()
                if not items:
                    print("No radio playlists saved yet. Add one with: yt --add-playlist 'URL'")
                else:
                    for idx, item in enumerate(items, 1):
                        print(f"{idx}. {item.get('title', 'Playlist')} ({len(item.get('tracks') or [])} tracks) — {item.get('url', '')}")
            elif args.remove_playlist:
                removed = remove_radio_playlist(args.remove_playlist)
                if not removed:
                    parser.exit(1, f"{parser.prog}: playlist not found: {args.remove_playlist}\n")
                print(f"Removed \"{removed.get('title', removed.get('url'))}\" from My Radio.")
            elif args.refresh_playlists:
                items = refresh_radio_playlists()
                if not items:
                    print("No radio playlists saved.")
                else:
                    for item in items:
                        print(f"Refreshed \"{item.get('title', 'Playlist')}\" ({len(item.get('tracks') or [])} tracks).")
        except Exception as error:
            parser.exit(1, f"{parser.prog}: {error}\n")
        return
    target = " ".join(args.target)
    radio = args.radio or (target.lower() == "radio" and not args.download)
    if args.download and not target:
        parser.error("--download needs a URL")
    if args.radio and args.download:
        parser.error("--radio and --download cannot be used together")
    if radio and target.lower() != "radio" and target:
        parser.error("--radio starts a station from your library")
    if args.download or args.lite:
        try:
            if args.download:
                from sawstream.download import download

                dest = download(target, audio_only=args.download == "mp3", quiet=False)
                print(f"Saved to {dest}")
            else:
                from sawstream.lite import play_lite

                raise SystemExit(asyncio.run(play_lite(target, radio, args.save)))
        except KeyboardInterrupt:
            raise SystemExit(130) from None
        except Exception as error:
            parser.exit(1, f"{parser.prog}: {error}\n")
        return

    from sawstream.app import SawStreamApp

    SawStreamApp(start_minimal=args.minimal, initial_target=target, start_radio=radio, save=args.save).run()
