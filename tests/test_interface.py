"""Terminal layout and interaction checks. No network, audio device or user files."""

import unittest
from unittest.mock import patch

from rich.cells import cell_len

from sawstream.app import SawStreamApp
from sawstream.artwork import idle_artwork
from sawstream.deck import banner, world
from sawstream.storage import DEFAULT_SETTINGS


class ArtworkTests(unittest.TestCase):
    def test_cell_widths(self):
        for width in (9, 54, 55, 60, 68, 95):
            self.assertLessEqual(max(map(cell_len, banner(width).plain.splitlines())), width)
        for picture, cols, rows in ((world(49, 9), 49, 9), (world(31, 7), 31, 7),
                                    (idle_artwork(), 22, 9)):
            lines = picture.plain.splitlines()
            self.assertEqual([cell_len(line) for line in lines], [cols] * rows)


class InterfaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for mock in (patch("sawstream.app.load_history", return_value=[]),
                     patch("sawstream.app.load_settings", return_value=DEFAULT_SETTINGS.copy()),
                     patch("sawstream.app.save_settings"),
                     patch("sawstream.desktop.DesktopPlayer.connect")):
            mock.start()
            self.addCleanup(mock.stop)
        self.app = SawStreamApp(save=False)

    async def test_start_at_selection_and_resize_during_playback(self):
        app = self.app
        async with app.run_test(size=(124, 24)) as pilot:
            self.assertTrue(app.query_one("#world").display)
            with patch.object(app, "_load_track") as start:
                await pilot.press("down", "shift+enter")
                start.assert_called_once()
            self.assertEqual(app.queue_idx, 1)
            self.assertEqual(app.queue, app._home_tracks)
            self.assertIsNot(app.queue[0], app._home_tracks[0])
            footer = app.query_one("#shortcuts")
            for width, height in ((62, 18), (80, 24), (90, 24), (100, 26), (124, 24)):
                await pilot.resize_terminal(width, height)
                # Textual batches resize events. Wait for the rendered layout,
                # not just the headless driver's new dimensions.
                for _ in range(25):
                    await pilot.pause(0.04)
                    if (footer.region.right, footer.region.bottom) == (width, height):
                        break
                self.assertEqual((footer.region.right, footer.region.bottom), (width, height))
                controls = app.query_one("#np-controls")
                for button in controls.query("Button"):
                    if button.display:
                        self.assertLessEqual(button.region.right, controls.region.right)
                self.assertEqual(app.query_one("#queue-table").max_scroll_x, 0)
                self.assertTrue(all(tab.region.right <= width for tab in app.query("Tab")))
            clear = app.query_one("#q-clear")
            self.assertTrue(await pilot.click(clear, offset=(clear.size.width // 2, 0)))
            await pilot.pause()
            self.assertFalse(app.queue)
            self.assertEqual(app.focused.id, "queue-table")
            self.assertEqual(app.query_one("#np-progress").total, 0)

    async def test_meters_dock_and_contextual_search(self):
        app = self.app
        with patch.object(app, "load_music"), patch.object(app, "_load_track"):
            async with app.run_test(size=(124, 24)) as pilot:
                app.replace_queue([{"title": "Test", "author": "Local"}])
                app._active_track = app.queue[0]
                app.is_loading_track = False
                bar = app.query_one("#np-progress")
                bar.update(total=180, progress=6)
                await pilot.pause()
                with patch.object(app.mpv, "seek_absolute") as seek:
                    await pilot.click("#np-progress", offset=(bar.size.width - 1, 0))
                    seek.assert_called_once_with(180)
                with patch.object(app, "_desktop_volume") as volume:
                    await pilot.click("#volume-meter", offset=(0, 0))
                    volume.assert_called_once_with(0)
                await pilot.press("3", "slash")
                self.assertEqual(app.focused.id, "music-input")
                await pilot.press("escape")
                self.assertEqual(app.focused.id, "music-table")
                self.assertTrue(app.query_one("#dock").display)
                await pilot.click("#dock-back")
                await pilot.pause()
                self.assertEqual(app.query_one("#tabs").active, "tab-np")
                self.assertEqual(app.focused.id, "queue-table")
                self.assertFalse(app.query_one("#dock").display)
