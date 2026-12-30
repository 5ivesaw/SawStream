"""Terminal layout and interaction checks. No network, audio device or user files."""

import unittest
from unittest.mock import patch

from rich.cells import cell_len

from sawstream.app import SawStreamApp
from sawstream.artwork import idle_artwork
from sawstream.deck import banner
from sawstream.scene import HomeAnimation, _center, fit, SIZE
from sawstream.kitty import placeholders
from sawstream.storage import DEFAULT_SETTINGS


class ArtworkTests(unittest.TestCase):
    def test_cell_widths(self):
        for width in (9, 54, 55, 60, 68, 95):
            self.assertLessEqual(max(map(cell_len, banner(width).plain.splitlines())), width)
        lines = idle_artwork().plain.splitlines()
        self.assertEqual([cell_len(line) for line in lines], [22] * 9)
        for grid, cols, rows in (((46, 8), 49, 9), ((28, 5), 31, 7)):
            frame = _center(placeholders(509, *grid), cols, rows)
            self.assertEqual([line.cell_length for line in frame], [cols] * rows)


class InterfaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for mock in (patch("sawstream.app.load_history", return_value=[]),
                     patch("sawstream.app.load_settings", return_value=DEFAULT_SETTINGS.copy()),
                     patch("sawstream.app.save_settings"),
                     patch("sawstream.desktop.DesktopPlayer.connect")):
            mock.start()
            self.addCleanup(mock.stop)
        self.app = SawStreamApp(save=False)

    async def click(self, pilot, selector, fraction=0.5):
        # Pilot calculates coordinates before flushing pending layout changes.
        # Wait for a stable, visible hit target and deliver exactly one click.
        widget = self.app.query_one(selector)
        previous = None
        for _ in range(25):
            await pilot.pause(0.04)
            region = widget.region
            if region.width and region.height and region == previous:
                x = round((region.width - 1) * fraction)
                hit, _ = self.app.get_widget_at(region.x + x, region.y)
                if hit is widget:
                    self.assertTrue(await pilot.click(widget, offset=(x, 0)))
                    await pilot.pause(0.04)
                    return
            previous = region
        self.fail(f"{selector} never became clickable at {previous}")

    async def test_background_results_stay_in_their_own_panels(self):
        app = self.app
        async with app.run_test(size=(80, 24)):
            app.set_status("Queue saved")
            row = ("Title [live]\npart 2", "Artist", "0:00", "example")
            with patch("sawstream.app.fetch_yt_feed", return_value=([row], "Test")):
                await app._load_feed("example", music=True)
            music = app.query_one("#music-table")
            self.assertEqual(music.border_subtitle, "1 result · Test")
            self.assertEqual(music.get_row_at(0)[0].plain, "Title [live] part 2")
            with patch("sawstream.app.ping_all_mirrors", return_value=[
                ("One", "one.test", "ONLINE", "12 ms"), ("Two", "two.test", "OFFLINE", "50 ms")
            ]):
                await app.check_mirrors().wait()
            self.assertEqual(app.query_one("#mirror-table").border_subtitle, "1 of 2 online")
            with patch("sawstream.app.scan_offline_library", return_value=[]):
                await app.scan_library().wait()
            self.assertEqual(app.query_one("#offline-table").border_subtitle, "0 files")
            self.assertEqual(str(app.query_one("#status-bar").render()), "Queue saved")

    @patch("sawstream.scene.cell_aspect", return_value=2.0)
    async def test_start_at_selection_and_resize_during_playback(self, _aspect):
        app = self.app
        async with app.run_test(size=(124, 24)) as pilot:
            animation = app.query_one(HomeAnimation)
            self.assertTrue(animation.display)
            self.assertIsNotNone(animation._grid)
            for width, height in ((189, 41), (80, 24), (45, 16), (124, 24)):
                await pilot.resize_terminal(width, height)
                for _ in range(30):
                    await pilot.pause(.04)
                    if (app.query_one("#shortcuts").region.right == width
                            and animation.display == (width != 45)
                            and (width == 45 or animation._grid == fit(*animation.size, SIZE, 2.0))):
                        break
                if width == 45:
                    self.assertFalse(animation.display)
                else:
                    self.assertTrue(animation.display)
                    self.assertEqual(animation._grid, fit(*animation.size, SIZE, 2.0))
                    self.assertLessEqual(animation.region.bottom, app.query_one("#queue-table").region.y)
                    self.assertLessEqual(app.query_one("#home-search").region.right, animation.region.x)
                    if width == 189:
                        self.assertGreater(animation._grid[0], 90)
            animation._ends = [30, 60, 90]
            with patch("sawstream.scene.monotonic", return_value=animation._started + .125):
                animation.advance()
                self.assertEqual(animation.index, 1)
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
            await self.click(pilot, "#q-clear")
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
                    await self.click(pilot, "#np-progress", 1)
                    seek.assert_called_once_with(180)
                with patch.object(app, "_desktop_volume") as volume:
                    await self.click(pilot, "#volume-meter", 0)
                    volume.assert_called_once_with(0)
                await pilot.press("3", "slash")
                self.assertEqual(app.focused.id, "music-input")
                await pilot.press("escape")
                self.assertEqual(app.focused.id, "music-table")
                self.assertTrue(app.query_one("#dock").display)
                await self.click(pilot, "#dock-back")
                self.assertEqual(app.query_one("#tabs").active, "tab-np")
                self.assertEqual(app.focused.id, "queue-table")
                self.assertFalse(app.query_one("#dock").display)
