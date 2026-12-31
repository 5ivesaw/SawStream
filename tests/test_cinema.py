import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sawstream import catalog, cinema


class CinemaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for module, name in ((cinema, "CONFIG_DIR"), (catalog, "CACHE_DIR")):
            mock = patch.object(module, name, self.root / "data")
            mock.start()
            self.addCleanup(mock.stop)

    def test_watchlist_handles_remakes_and_rejects_local_paths(self):
        first = cinema.Entry("Test", "1999", "7", "Film", "Test")
        second = cinema.Entry("Test", "2020", "7", "Film", "Test")
        self.assertTrue(cinema.toggle(first))
        self.assertTrue(cinema.toggle(second))
        self.assertFalse(cinema.toggle(first))
        self.assertEqual(cinema.watchlist(), [second])
        cinema.save_json(cinema.CONFIG_DIR / "watchlist.json", [["t", "y", "s", "l", "q", "/tmp/a"]])
        self.assertFalse(cinema.watchlist())

    def test_episode_cache_and_specials(self):
        with patch.object(cinema, "http_json", return_value=[
            {"season": 1, "number": None, "name": "Special"},
            {"season": 2, "number": 4, "name": "Pilot", "airdate": "2020-02-03"}
        ]) as fetch:
            rows, _ = cinema.tv_feed("123", episodes=True)
            self.assertEqual(rows, [("S02E04  Pilot", "2020-02-03", "—", "—", "S02E04")])
            self.assertEqual(cinema.tv_feed("123", episodes=True)[0], rows)
            fetch.assert_called_once()

    def test_tv_mirror_failover(self):
        show = {"name": "Test", "id": "tt12345", "genres": ["Drama"]}
        videos = [{"season": 1, "episode": i, "name": "Test"} for i in (10, 2)]
        with patch.object(cinema, "CINEMETA_MIRRORS", ["https://one.test", "https://two.test"]), \
                patch.object(cinema, "http_json", side_effect=[
                    TimeoutError(), {}, {"metas": [show]}, {"meta": {"videos": videos}},
                    OSError(), {"meta": {"videos": videos}}]):
            shows, source = cinema.tv_feed("Test")
            self.assertEqual(source, "Cinemeta")
            for key in (shows[0][4], "123:tt12345"):
                rows, _ = cinema.tv_feed(key, episodes=True)
                self.assertEqual([r[4] for r in rows], ["S01E02", "S01E10"])

    def test_local_episodes_and_resume(self):
        folder = self.root / "Series" / "Season 2"
        folder.mkdir(parents=True)
        for n in (10, 2):
            (folder / f"S02E{n}.mkv").write_bytes(b"data")
        path = folder / "S02E2.mkv"
        self.assertEqual(cinema.match_local(self.root, "Series", episode="S02E02"), path)
        self.assertIsNone(cinema.match_local(self.root, "Other", episode="S02E02"))
        self.assertEqual(cinema.local_entries(self.root)[0].path, path)
        args = cinema.player_args(path, "English")
        self.assertIn("--slang=eng", args)
        self.assertEqual(args[-2:], ["--", str(path)])
        (cinema.resume_dir(path) / "position").write_text("start=72.500\n")
        watched = cinema.local_entries(self.root, continuing=True)
        self.assertEqual([(entry.path, entry.year) for entry in watched], [(path, "1:12")])

    def test_series_guide_matches_nested_folders_and_resume(self):
        folder = self.root / "TV" / "Example (2020)" / "Season 1"
        folder.mkdir(parents=True)
        episode = folder / "S01E01 Pilot.mkv"
        episode.write_bytes(b"local")
        (self.root / "Example.S01E01.avi").write_bytes(b"other")
        cinema.player_args(episode, "Auto")
        (cinema.resume_dir(episode) / "saved").write_text("start=75.0\n")
        series = cinema.Entry("Example", "2020", "8", "Drama", "Example", "20")
        feed = [("S01E01  Pilot", "2020", "7", "42 min", "S01E01"),
                ("S01E02  Later", "2020", "8", "45 min", "S01E02")]
        first, second = cinema.guide(self.root, series, feed)
        self.assertEqual(first.path, episode)
        self.assertEqual(first.label, "↻ 1:15")
        self.assertIsNone(second.path)
        self.assertEqual(second.label, "45 min")

    def test_season_stops_at_missing_or_ambiguous_files(self):
        def video(name):
            path = self.root / name
            path.write_bytes(b"test")
            return path
        first = video("Show.S01E09.mkv")
        second = video("Show_s1e10_Title.mp4")
        video("Show.S01E12.mkv")
        video("Another.S01E11.mkv")
        video("Show.S02E11.mkv")
        self.assertEqual(cinema.season_files(self.root, first), [first, second])
        third = video("Show S01E11.mkv")
        self.assertEqual(cinema.season_files(self.root, first)[:3], [first, second, third])
        video("Show.S01E11.mp4")
        self.assertEqual(cinema.season_files(self.root, first), [first, second])
        self.assertIsNone(cinema.match_local(self.root, "Show", episode="S01E11"))
        args = cinema.player_args(first, "Off", [second])
        self.assertIn("--sid=no", args)
        self.assertEqual(args.count("--{"), 2)
        self.assertEqual(args.count("--}"), 2)
        self.assertLess(args.index(str(first)), args.index(str(second)))
        for file in (first, second):
            self.assertIn(f"--watch-later-dir={cinema.resume_dir(file)}", args)

    def test_helper_options_precede_history_or_query(self):
        self.assertEqual(cinema.helper_args("lobster", None, "720", "Off"),
                         ["lobster", "-q", "720", "-n", "-c"])
        self.assertEqual(cinema.helper_args("lobster", "-c", "Auto", "Spanish", True),
                         ["lobster", "-l", "spanish", "-d", "--", "-c"])


class MovieInterfaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_tv_watchlist_filter_and_play(self):
        from sawstream.app import SawStreamApp
        with tempfile.TemporaryDirectory() as tmp, patch.object(cinema, "CONFIG_DIR", Path(tmp)), \
                patch("sawstream.desktop.DesktopPlayer.connect"), \
                patch("sawstream.app.fetch_movies_feed", return_value=([], "test")), \
                patch.object(cinema, "tv_feed", side_effect=[
                    ([("Example", "2012", "8", "Drama", "456")], "TVmaze"),
                    ([("S01E01  Pilot", "2012", "8", "45 min", "S01E01"),
                      ("S02E01  Later", "2013", "9", "48 min", "S02E01")], "TVmaze")
                ]):
            app = SawStreamApp(save=False)
            async with app.run_test(size=(124, 28)) as pilot:
                await pilot.press("5")
                await app.load_movies("example", "tv").wait()
                app._movie_action("bookmark")
                await app.load_movies("", "list").wait()
                self.assertEqual(app.movie_rows[0].show_id, "456")
                app._movie_action("stream")
                for _ in range(40):
                    await pilot.pause(.05)
                    if app._movie_mode == "episodes":
                        break
                app._search_movies("s02")
                self.assertEqual(len(app.movie_rows), 1)
                with patch.object(app, "_resolve_movie") as resolve:
                    app._movie_action("stream")
                    resolve.assert_called_once_with("Example", "2012", "S02E01")

    async def test_play_season_and_refresh_resume(self):
        from sawstream.app import SawStreamApp
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp, patch.object(cinema, "CONFIG_DIR", Path(tmp) / "data"), \
                patch("sawstream.app.MOVIE_DIR", Path(tmp)), \
                patch("sawstream.desktop.DesktopPlayer.connect"):
            first, second = [Path(tmp, f"Series.S01E0{i}.mp4") for i in (1, 2)]
            for path in (first, second):
                path.write_bytes(b"test")
            app = SawStreamApp(save=False)
            async with app.run_test(size=(124, 28)):
                await app.load_movies("", "local").wait()
                self.assertTrue(app.query_one("#movie-season").display)
                with patch.object(app, "_play_movie_file") as play:
                    await app._play_season(first).wait()
                    play.assert_called_once_with(first, [second])
                cinema.resume_dir(second).mkdir(parents=True)
                (cinema.resume_dir(second) / "saved").write_text("start=125.0\n")
                await app._observe_video(Mock(returncode=0)).wait()
                self.assertEqual(app.movie_rows[1].year, "2:05")
                self.assertEqual(app._selected_movie().path, first)
