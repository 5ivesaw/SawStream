import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sawstream import catalog, mirrors


class FallbackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cache = patch.object(catalog, "CACHE_DIR", Path(temp.name))
        cache.start()
        self.addCleanup(cache.stop)

    def test_search_fallback(self):
        item = {"url": "/watch?v=abcdefghijk", "title": "Example", "duration": 90}
        with patch.object(mirrors.yt_dlp, "YoutubeDL") as client, \
                patch.object(mirrors, "PIPED_MIRRORS", ["https://one.test", "https://two.test"]), \
                patch.object(mirrors, "http_json", side_effect=[TimeoutError(), {"items": [item]}]):
            client.return_value.__enter__.return_value.extract_info.return_value = {}
            rows, source = mirrors.fetch_yt_feed("example")
            self.assertEqual(source, "two.test")
            self.assertEqual(rows[0][-1], "https://www.youtube.com/watch?v=abcdefghijk")

    def test_anime_and_cache(self):
        data = {"data": [{"attributes": {"canonicalTitle": "Example"}}]}
        with patch.object(mirrors, "http_json", side_effect=[TimeoutError(), {}, data]) as fetch:
            rows, source = mirrors.fetch_anime_feed("example")
            self.assertEqual(source, "KITSU")
            self.assertEqual(mirrors.fetch_anime_feed("example")[0], rows)
            self.assertEqual(fetch.call_count, 3)
        with patch.object(mirrors, "http_json", side_effect=TimeoutError()), \
                patch("sawstream.catalog.time.time", return_value=catalog.time.time() + 600):
            self.assertIn("OFFLINE CACHE", mirrors.fetch_anime_feed("example")[1])
            self.assertFalse(mirrors.fetch_anime_feed("other")[0])

    def test_movie_fallback(self):
        with patch.object(mirrors, "CINEMETA_MIRRORS", ["https://one.test", "https://two.test"]), \
                patch.object(mirrors, "http_json", side_effect=[{}, {}, {}, [{"name": "Show"}]]):
            rows, source = mirrors.fetch_movies_feed("test")
            self.assertEqual(source, "TVMAZE API")
            self.assertEqual(rows[0][-1], "Show")

    def test_movie_catalog_rejects_invalid_results_and_tries_second_host(self):
        invalid = {"metas": [{"type": "series", "name": "Wrong kind"}, {"type": "movie"}]}
        valid = {"metas": [{"type": "movie", "name": "A/B", "releaseInfo": "2024"}]}
        with patch.object(mirrors, "CINEMETA_MIRRORS", ["https://one.test", "https://two.test"]), \
                patch.object(mirrors, "http_json", side_effect=[TimeoutError(), invalid, valid]) as fetch:
            rows, source = mirrors.fetch_movies_feed("A/B")
            self.assertEqual(rows, [("A/B", "2024", "—", "Movie", "A/B")])
            self.assertIn("two.test", source)
            self.assertEqual(fetch.call_args.args[0], "https://two.test/catalog/movie/top/search=A%2FB.json")

    def test_movie_home_has_year_rating_and_genres(self):
        movie = dict(type="movie", name="Test", year=1999, imdbRating="8.2", genres=["Drama", "Action"])
        with patch.object(mirrors, "CINEMETA_MIRRORS", ["https://one.test"]), \
                patch.object(mirrors, "http_json", return_value={"metas": [movie]}) as fetch:
            rows, _ = mirrors.fetch_movies_feed()
            self.assertEqual(rows, [("Test", "1999", "8.2/10", "Drama, Action", "Test")])
            self.assertEqual(fetch.call_args.args[0], "https://one.test/catalog/movie/top.json")

    def test_backoff(self):
        with patch.object(mirrors, "_json_request", side_effect=TimeoutError()) as get:
            for _ in range(2):
                with self.assertRaises(OSError):
                    mirrors.http_json("https://offline.test/api")
            self.assertEqual(get.call_count, 1)

    def test_bad_status_payload(self):
        with patch.object(mirrors, "_json_request", return_value={}):
            self.assertFalse(any(row[2] == "ONLINE" for row in mirrors.ping_all_mirrors()))

    def test_retry_preserves_video(self):
        with patch.object(mirrors, "_extract_audio", side_effect=[None, {"id": "abcdefghijk"}]) as resolve:
            self.assertEqual(mirrors.resolve_audio_stream("https://youtu.be/abcdefghijk")["id"], "abcdefghijk")
            self.assertIn("abcdefghijk", resolve.call_args.args[0])

    def test_mal_fallback(self):
        item = {"name": "Akira", "payload": {"score": "8.16", "status": "Finished Airing"}}
        data = {"categories": [{"type": "anime", "items": [item]}]}
        with patch.object(mirrors, "http_json", side_effect=[TimeoutError(), data]):
            rows, source = mirrors.fetch_anime_feed("akira")
            self.assertEqual(source, "MYANIMELIST")
            self.assertEqual(rows[0], ("Akira", "?", "8.16", "Finished Airing", "Akira"))

    def test_probe_recovers_during_backoff(self):
        host = "https://mirror.test"
        with patch.object(mirrors, "INVIDIOUS_MIRRORS", [host]), \
                patch.object(mirrors, "_json_request", side_effect=TimeoutError()):
            with self.assertRaises(TimeoutError):
                mirrors._mirror_search(host, "test", False)
            data = [{"title": "Example", "videoId": "abcdefghijk"}]
            with patch.object(mirrors, "_json_request", return_value=data):
                self.assertEqual(mirrors.ping_all_mirrors()[-1][2], "ONLINE")
                self.assertEqual(len(mirrors._mirror_search(host, "test", False)), 1)

    def test_public_playlist_includes_non_music_videos(self):
        from sawstream import music
        first = music.track_from_video("abcdefghijk", "First")
        second = music.track_from_video("ABCDEFGHIJK", "Second")
        with patch.object(music, "_music_client") as client, \
                patch.object(mirrors, "extract_media_in_process", return_value=[first, second]):
            client.return_value.__enter__.return_value.get_playlist.return_value = {"tracks": [first]}
            result = music.fetch_playlist("https://www.youtube.com/playlist?list=PLexample")
            self.assertEqual([row["title"] for row in result["tracks"]], ["First", "Second"])
