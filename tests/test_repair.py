import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from PIL import Image

from sawstream import mirrors, wintools, scene


class RepairTests(unittest.TestCase):
    def test_blocked_music_folder_still_plays(self):
        from sawstream.app import SawStreamApp
        app = SawStreamApp(save=True)
        self.addCleanup(app.mpv.shutdown)
        track = {"id": "abcdefghijk", "title": "Test"}
        with patch("sawstream.app.make_partial_record_path", side_effect=PermissionError), \
                patch.object(app.mpv, "play_source") as play:
            app._start_player(app._play_token, track, "test", {}, True)
            self.assertEqual(play.call_args.kwargs["partial_path"], "")
            self.assertTrue(track["_recording_unavailable"])

    def test_signed_stream_headers(self):
        headers = {"User-Agent": "test", "Sec-Fetch-Mode": "navigate"}
        for host in ("manifest.googlevideo.com", "rr1.googlevideo.com"):
            self.assertEqual(mirrors.playback_headers(f"https://{host}/video", headers), {})
        self.assertEqual(mirrors.playback_headers("https://notgooglevideo.com/v", headers), headers)

    def test_windows_format_and_retry(self):
        with patch.object(mirrors.os, "name", "nt"), patch.object(mirrors.yt_dlp, "YoutubeDL") as factory:
            factory.return_value.__enter__.return_value.extract_info.return_value = {
                "id": "abcdefghijk", "url": "https://manifest.googlevideo.com/v",
                "http_headers": {"Sec-Fetch-Mode": "navigate"}}
            url = "https://youtu.be/abcdefghijk"
            result = mirrors.resolve_audio_stream(url)
            self.assertFalse(result["http_headers"])
            self.assertIn("m3u8", factory.call_args.args[0]["format"])
            mirrors.resolve_audio_stream(url, retry=True)
            self.assertIn("protocol=https", factory.call_args.args[0]["format"])

    def test_existing_player_with_stale_path(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"ProgramFiles": tmp, "PATH": ""}):
            player = Path(tmp, "MPV Player", "mpv.exe")
            player.parent.mkdir()
            player.touch()
            with patch.object(wintools, "PACKAGES", {"mpv": "shinchiro.mpv"}), \
                    patch.object(wintools.subprocess, "run") as run:
                wintools.configure(install=True)
                run.assert_not_called()
                self.assertEqual(wintools.locate("mpv"), player)

    def test_winget_no_upgrade_rechecks_and_continues(self):
        with patch.object(wintools, "locate", side_effect=[None, Path("MPV Player/mpv.exe"), Path("ffmpeg.exe"), Path("deno.exe")]) as locate, \
                patch.object(wintools.shutil, "which", side_effect=lambda exe: exe == "winget"), \
                patch.dict(os.environ), patch.object(wintools.subprocess, "run", return_value=Mock(returncode=2316632107)):
            wintools.configure(install=True)
            self.assertEqual(locate.call_count, 4)
            self.assertIn("MPV Player", os.environ["PATH"])

    def test_unicode_animation(self):
        frames = list(scene._frames(scene.SOURCE))
        self.assertEqual(len(frames), 54)
        self.assertEqual(sum(t for _, t in frames), 900)
        samples = set()
        for frame, _ in frames:
            rows = scene._braille(frame, 49, 9)
            self.assertEqual([row.cell_length for row in rows], [49] * 9)
            text = "".join(row.text for row in rows)
            self.assertTrue(all(c == " " or 0x2800 <= ord(c) <= 0x28ff for c in text))
            samples.add(text)
        self.assertGreater(len(samples), 45)

    def test_reactive_motion(self):
        from sawstream.pulse import Pulse
        pulse = Pulse()
        state = dict(token=1, pos=0, meter={"lavfi.astats.Overall.RMS_level": "-15"})
        self.assertFalse(pulse.sample(state)[1])
        state["pos"] = .34
        motion = pulse.sample(state)
        self.assertTrue(motion[1])
        self.assertGreater(motion[0], .34)
        self.assertEqual(pulse.sample(dict(state, paused=True)), motion)
        self.assertFalse(pulse.sample(dict(state, muted=True))[1])
        self.assertEqual(pulse.sample(dict(state, seek_seq=2)), (.34, False))

    def test_fit_preserves_aspect_and_bounds(self):
        for w, h in ((23, 5), (48, 10), (115, 20), (230, 38)):
            for aspect in (1.7, 2.0, 2.4):
                cols, rows = scene.fit(w, h, scene.SIZE, aspect)
                self.assertTrue(0 < cols <= w and 0 < rows <= h)
                self.assertAlmostEqual(cols / aspect * 78 / 220, rows, delta=.51)

    def test_local_gif_frames(self):
        with TemporaryDirectory() as directory:
            a, b = [Image.new("RGB", (10, 10), color) for color in ("white", "black")]
            path = Path(directory, "home.gif")
            a.save(path, save_all=True, append_images=[b], duration=[60, 150])
            frames = [(scene._braille(im, 34, 7), delay) for im, delay in scene._frames(path)]
            self.assertEqual([delay for _, delay in frames], [60, 150])
            self.assertNotEqual(frames[0][0][0].text, frames[1][0][0].text)


class StreamTests(unittest.TestCase):
    def test_hls_recording_after_rejected_headers(self):
        """Reproduce the reported mpv failure with a silent, local HLS server."""
        import shutil
        import subprocess
        import threading
        import time
        from functools import partial
        from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
        from sawstream.engine import HeadlessMPV

        if not shutil.which("ffmpeg") or not shutil.which("mpv"):
            self.skipTest("Requires FFmpeg and mpv")
        rejected = []

        class Handler(SimpleHTTPRequestHandler):
            def do_GET(self):
                if self.headers.get("Sec-Fetch-Mode"):
                    rejected.append(self.path)
                    self.send_error(403)
                else:
                    super().do_GET()

            def log_message(self, *args):
                pass

        popen = subprocess.Popen
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc",
                            "-t", "4", "-c:a", "aac", "-f", "hls", "-hls_time", "1",
                            "sample.m3u8"], cwd=root, check=True)
            with ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=tmp)) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                url = f"http://127.0.0.1:{server.server_port}/sample.m3u8"
                player = HeadlessMPV()
                headers = {"Sec-Fetch-Mode": "navigate"}
                try:
                    with patch("subprocess.Popen", lambda args, **kw: popen([*args, "--ao=null"], **kw)):
                        player.play_source(url, token=1, headers=headers)
                        for _ in range(160):
                            if player.snapshot_state()["phase"] == "error":
                                break
                            time.sleep(.05)
                        self.assertTrue(rejected)
                        self.assertEqual(player.snapshot_state()["phase"], "error")
                        clean = mirrors.playback_headers("https://manifest.googlevideo.com/test", headers)
                        player.play_source(url, token=2, headers=clean,
                                           partial_path=str(root / "partial.mka"), final_path=str(root / "saved.mka"))
                        for _ in range(160):
                            if player.snapshot_state()["phase"] == "eof":
                                break
                            time.sleep(.05)
                        self.assertEqual(player.snapshot_state()["phase"], "eof")
                        self.assertTrue(player.finalize_recording())
                        self.assertGreater((root / "saved.mka").stat().st_size, 0)
                finally:
                    player.shutdown()
                    server.shutdown()
                    thread.join()
