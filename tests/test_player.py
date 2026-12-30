import asyncio
import shutil
import subprocess
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from sawstream import storage
from sawstream.app import SawStreamApp
from sawstream.engine import HeadlessMPV
from sawstream.targets import clean_dropped_text, resolve_target


class StorageTests(unittest.TestCase):
    def test_paths(self):
        self.assertEqual(clean_dropped_text(r'C:\Music\A.mp3'), r'C:\Music\A.mp3')
        self.assertEqual(clean_dropped_text('file:///C:/My%20Files/a.wav'), "C:/My Files/a.wav")
        self.assertEqual(storage.sanitize_filename("CON"), "_CON")
        with self.assertRaises(ValueError):
            resolve_target("/missing-folder-sawstream/audio.mp3")

    def test_recording(self):
        with tempfile.TemporaryDirectory() as root:
            partial, final = Path(root, "partial"), Path(root, "saved")
            partial.write_bytes(b"partial")
            self.assertFalse(storage.commit_partial_recording(partial, final, False))
            self.assertFalse(partial.exists())
            partial.write_bytes(b"first")
            self.assertTrue(storage.commit_partial_recording(partial, final, True))
            partial.write_bytes(b"second")
            self.assertFalse(storage.commit_partial_recording(partial, final, True))
            self.assertEqual(final.read_bytes(), b"first")

    def test_favorites(self):
        with tempfile.TemporaryDirectory() as root, patch.object(storage, "FAVORITES_FILE", Path(root, "fav.json")):
            row = dict(id="123", title="Track", author="Test")
            self.assertTrue(storage.toggle_favorite(row))
            self.assertFalse(storage.toggle_favorite(row))
            self.assertEqual(storage.load_favorites(), [])


class DeckTests(unittest.IsolatedAsyncioTestCase):
    async def test_home_resize_search_and_play(self):
        with patch("sawstream.app.load_history", return_value=[]), \
                patch("sawstream.desktop.DesktopPlayer.connect"):
            app = SawStreamApp()
            async with app.run_test(size=(124, 24)) as pilot:
                table = app.query_one("#queue-table")
                self.assertGreater(table.row_count, 0)
                self.assertFalse(app.query_one("#np-top").display)
                self.assertIs(app.focused, table)
                for width in (80, 124):
                    await pilot.resize_terminal(width, 24)
                    await pilot.pause()
                    self.assertEqual(table.max_scroll_x, 0)
                    self.assertLessEqual(app.query_one("#home-offline").region.right, width)
                    logo = app.query_one("#welcome")
                    self.assertLessEqual(max(map(len, logo.render().plain.splitlines())), logo.size.width)
                with patch.object(app, "replace_queue") as play:
                    await pilot.press("down", "enter")
                    play.assert_called_once_with([app._home_tracks[1]])
                await pilot.press("slash")
                self.assertEqual(app.focused.id, "home-input")
                with patch("sawstream.app.fetch_yt_feed", return_value=([], "test")):
                    await pilot.press("a", "b", "enter")
                    await pilot.pause()
                    self.assertEqual(app.query_one("#tabs").active, "tab-music")
                    self.assertEqual(app.query_one("#music-input").value, "ab")

    async def test_deck(self):
        with tempfile.TemporaryDirectory() as root, patch.object(storage, "CONFIG_DIR", Path(root)), \
                patch("sawstream.app.load_settings", return_value=storage.DEFAULT_SETTINGS.copy()), \
                patch("sawstream.desktop.DesktopPlayer.connect"):
            app = SawStreamApp(save=False)
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                table = app.query_one("#queue-table")
                self.assertGreaterEqual(table.size.height, 4)
                app.queue = [dict(title=str(n), author="test", headers={"private": True}) for n in range(3)]
                app.queue_idx = 1
                app.refresh_queue_table()
                await pilot.press("question_mark", "escape", "f1", "shift+up", "ctrl+s")
                self.assertEqual(app.queue_idx, 0)
                self.assertEqual(app.queue[0]["title"], "1")
                rows, index = storage.load_queue()
                self.assertEqual(index, 0)
                self.assertNotIn("headers", rows[0])
                with patch.object(app, "play_queue_index") as play:
                    await pilot.press("ctrl+o")
                    play.assert_called_with(0)
                    app.settings["repeat_mode"] = "ALL"
                    app.action_prev_track()
                    play.assert_called_with(2)
                with patch("sawstream.app.save_settings") as save:
                    app.action_vol_down()
                    self.assertTrue(save.call_args.args[0]["auto_save_music"])
                await pilot.press("v")
                self.assertTrue(app.minimal_mode)


@unittest.skipUnless(shutil.which("mpv"), "mpv needed")
class EngineTests(unittest.TestCase):
    def test_ipc(self):
        original = subprocess.Popen

        def silent(args, **kwargs):
            return original([*args, "--ao=null"], **kwargs)

        with tempfile.TemporaryDirectory() as root, patch("subprocess.Popen", silent):
            source = str(Path(root, "silent audio.wav"))
            with wave.open(source, "wb") as audio:
                audio.setparams((1, 2, 8000, 0, "NONE", ""))
                audio.writeframes(bytes(32000))
            player = HeadlessMPV()
            try:
                player.play_source(source, token=1)
                for _ in range(100):
                    if player.snapshot_state().get("phase") == "playing":
                        break
                    time.sleep(.02)
                self.assertEqual(player.snapshot_state()["phase"], "playing")
                player.toggle_pause()
                self.assertTrue(player._command("get_property", "pause"))
                player.adjust_volume(50)
                self.assertEqual(player._command("get_property", "volume"), 150)
                player.play_source(source, token=2)
                self.assertFalse(player._command("get_property", "pause"))
                for _ in range(200):
                    if player.snapshot_state().get("phase") == "eof":
                        break
                    time.sleep(.02)
                self.assertEqual(player.snapshot_state()["phase"], "eof")
            finally:
                player.shutdown()


class ExternalPlayerTests(unittest.TestCase):
    def test_movie_title_is_not_consumed_by_download_flag(self):
        with tempfile.TemporaryDirectory() as folder, patch("sawstream.app.MOVIE_DIR", Path(folder)), \
                patch("sawstream.app.shutil.which", return_value="lobster"):
            app = SawStreamApp(save=False)
            self.addCleanup(app.mpv.shutdown)
            app.settings["auto_save_movies"] = True
            with patch.object(app, "_run_helper") as helper:
                app.launch_movie("Movie title")
                helper.assert_called_once_with(["lobster", "-d", "--", "Movie title"], Path(folder))

    def test_watch_link(self):
        app = SawStreamApp(save=False)
        self.addCleanup(app.mpv.shutdown)
        with patch.dict("os.environ", SAWSTREAM_REGION="GB"), patch.object(app, "open_url") as browser, \
                patch.object(app, "set_status"):
            app._where_to_watch("A & B")
            browser.assert_called_once_with("https://www.justwatch.com/gb/search?q=A+%26+B")
