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
        with patch.object(mirrors, "http_json", side_effect=[{}, {}, {}, [{"name": "Show"}]]):
            rows, source = mirrors.fetch_movies_feed("test")
            self.assertEqual(source, "TVMAZE API")
            self.assertEqual(rows[0][-1], "Show")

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
