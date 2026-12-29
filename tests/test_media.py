"""Exercise yt-dlp and FFmpeg with locally generated, silent media."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from sawstream import download, scraper


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class MediaTests(unittest.TestCase):
    def test_download_and_archive_both_formats(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run([
                "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=size=160x120",
                "-f", "lavfi", "-i", "anullsrc", "-t", "1", "-c:v", "mpeg4",
                "-c:a", "aac", str(root / "fixture.mp4"),
            ], check=True)
            handler = partial(SimpleHTTPRequestHandler, directory=temp)
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server, \
                    patch.object(download, "MUSIC_DIR", root / "music"), \
                    patch.object(download, "VIDEO_DIR", root / "video"), \
                    patch.object(scraper, "SCRAPE_DIR", root / "archive"):
                url = f"http://127.0.0.1:{server.server_port}/fixture.mp4"
                row = dict(id="fixture", title="Test", duration=1, section="VIDEOS",
                           playlist="", webpage_url=url)
                channel = dict(channel_name="Local", items=[row])
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    for audio in (True, False):
                        dest = download.download(url, audio)
                        folder, saved, failed = scraper.archive_channel_media(channel, audio)
                        self.assertEqual((saved, failed), (1, 0))
                        self.assertTrue((folder / "videos.csv").is_file())
                        for directory, ext in [(dest, "mp3" if audio else "mp4"),
                                               (folder, "mp3" if audio else "mkv")]:
                            path, = directory.rglob("*." + ext)
                            duration = subprocess.check_output([
                                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                                "-of", "csv=p=0", str(path),
                            ], text=True)
                            self.assertGreater(float(duration), 0.9)
                finally:
                    server.shutdown()
                    thread.join()
