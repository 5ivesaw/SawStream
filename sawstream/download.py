"""Download options shared by the terminal interface and the command line."""

from sawstream.storage import MUSIC_DIR, VIDEO_DIR, extract_vid_id, normalize_url


def download(url: str, audio_only: bool, *, quiet: bool = True):
    import yt_dlp

    url = normalize_url(url)
    dest = MUSIC_DIR if audio_only else VIDEO_DIR
    dest.mkdir(parents=True, exist_ok=True)
    opts = {
        "quiet": quiet, "no_warnings": quiet, "noprogress": quiet,
        "socket_timeout": 10, "retries": 2, "extractor_retries": 1,
        "noplaylist": bool(extract_vid_id(url)),
        "outtmpl": str(dest / "%(title).120B [%(id)s].%(ext)s"),
        "format": "bestaudio/best" if audio_only else "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]",
    }
    if audio_only:
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "0"}]
    else:
        opts["merge_output_format"] = "mp4"
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    return dest
