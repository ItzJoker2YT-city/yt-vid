"""Smoke tests for the YT Studio backend + halmblog_client parsers.

Run:  python -m unittest discover -s tests -v
No network access is required.
"""
import os
import sys
import unittest

os.environ["DISABLE_BACKGROUND_JOBS"] = "1"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as app_module  # noqa: E402
import engine  # noqa: E402
from halmblog_client.parsers import parse_listing_page, parse_song_page  # noqa: E402

CARD_HTML = """
<a class="hlh-story sm" href="https://www.halmblog.com/listen/foo-bar/">
  <span class="hlh-img"><img data-lazy-src="https://www.halmblog.com/img.jpg" src="data:image/svg+xml,x"></span>
  <span class="hlh-body"><span class="hlh-cat">Ghana Music</span>
  <b class="hlh-t">Bar by Foo</b>
  <span class="hlh-foot"><small>⏱ 3 hours ago</small><em>LISTEN →</em></span></span>
</a>
<a class="hlh-story sm" href="https://www.halmblog.com/listen/news-item/">
  <span class="hlh-body"><span class="hlh-cat">Entertainment News</span>
  <b class="hlh-t">Some news</b></span>
</a>
"""

SONG_HTML = """
<html><head>
<meta property="og:image" content="https://www.halmblog.com/wp-content/uploads/cover.jpg">
<script type="application/ld+json">
{"@context":"https://schema.org","@graph":[
 {"@type":"MusicRecording","name":"Yayra","byArtist":{"@type":"MusicGroup","name":"Enam"},
  "datePublished":"2026-12-24T12:23:27+00:00","genre":"Ghana Music",
  "image":"https://www.halmblog.com/wp-content/uploads/cover.jpg","url":"https://www.halmblog.com/listen/enam-yayra/"},
 {"@type":"BlogPosting","headline":"Download MP3: Yayra by Enam","datePublished":"2026-12-24T12:23:27+00:00"}
]}
</script></head>
<body><h1>Yayra by Enam</h1>
<a href="https://www.halmblog.com/wp-content/uploads/2026/12/Enam-Yayra.mp3">Download</a>
<div class="postid-1986944"></div></body></html>
"""


class ParserTests(unittest.TestCase):
    def test_listing_parses_cards_and_filters_news(self):
        songs = parse_listing_page(CARD_HTML)
        self.assertEqual(len(songs), 1)
        s = songs[0]
        self.assertEqual((s.title, s.artist), ("Bar", "Foo"))
        self.assertEqual(s.page_url, "https://www.halmblog.com/listen/foo-bar/")
        self.assertEqual(s.thumbnail, "https://www.halmblog.com/img.jpg")
        self.assertIn("3 hours ago", s.published_text)

    def test_song_page_parses_json_ld_and_mp3(self):
        song = parse_song_page(SONG_HTML, "https://www.halmblog.com/listen/enam-yayra/")
        self.assertEqual(song.title, "Yayra")
        self.assertEqual(song.artist, "Enam")
        self.assertEqual(song.publish_date, "2026-12-24T12:23:27+00:00")
        self.assertEqual(song.category, "Ghana Music")
        self.assertEqual(song.post_id, "1986944")
        self.assertTrue(song.mp3_url.endswith("Enam-Yayra.mp3"))


class EngineHelperTests(unittest.TestCase):
    def test_validate_trim(self):
        self.assertEqual(engine.validate_trim("1:05"), "1:05")
        self.assertEqual(engine.validate_trim("01:02:03"), "01:02:03")
        self.assertIsNone(engine.validate_trim("abc"))
        self.assertIsNone(engine.validate_trim(""))
        self.assertIsNone(engine.validate_trim(None))

    def test_safe_filename(self):
        self.assertEqual(engine._safe_filename('a/b:c*?"<>|'), "abc")
        self.assertEqual(engine._safe_filename(""), "audio")
        self.assertEqual(len(engine._safe_filename("x" * 500)), 120)

    def test_unknown_task_retry(self):
        self.assertIsNone(engine.retry_task("does-not-exist"))


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = app_module.app.test_client()

    def test_health_and_headers(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(data["status"], "ok")
        self.assertIn("version", data)
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")

    def test_home_and_pwa_assets(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"ghana-live-filter", r.data)
        self.assertIn(b"manifest.webmanifest", r.data)
        self.assertEqual(self.client.get("/manifest.webmanifest").status_code, 200)
        self.assertEqual(self.client.get("/sw.js").status_code, 200)

    def test_json_errors(self):
        r = self.client.get("/api/does-not-exist")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.get_json()["error"], "Not found")
        r = self.client.delete("/api/status")
        self.assertEqual(r.status_code, 405)
        self.assertIn("error", r.get_json())

    def test_download_validation(self):
        r = self.client.post("/api/download", json={"urls": ["http://127.0.0.1/x"]})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/download", json={"urls": ["https://youtu.be/x"], "trim_start": "bad"})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/download", json={"urls": "not-a-list"})
        self.assertEqual(r.status_code, 400)

    def test_ghana_link_validation(self):
        r = self.client.post("/api/ghana-music/detail", json={"url": "http://127.0.0.1/listen/x/"})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/ghana-music/download", json={"mp3_url": "http://evil.example/x.mp3"})
        self.assertEqual(r.status_code, 400)

    def test_search_requires_query(self):
        r = self.client.post("/api/search", json={"query": ""})
        self.assertEqual(r.status_code, 400)

    def test_ghana_music_clamps_paging(self):
        r = self.client.get("/api/ghana-music?page=-3&limit=100000")
        self.assertEqual(r.status_code, 200)
        self.assertIn("songs", r.get_json())

    def test_history_delete_validation(self):
        self.assertEqual(self.client.post("/api/history/delete", json={}).status_code, 400)
        self.assertEqual(self.client.post("/api/history/delete", json={"id": "nope"}).status_code, 404)

    def test_retry_and_stream_unknown(self):
        self.assertEqual(self.client.post("/api/task/nope/retry").status_code, 404)
        self.assertEqual(self.client.get("/api/stream/nope").status_code, 404)

    def test_settings_patch(self):
        r = self.client.patch("/api/settings", json={"default_quality": "999"})
        self.assertEqual(r.status_code, 400)
        r = self.client.patch("/api/settings", json={"default_quality": "320"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["default_quality"], "320")


if __name__ == "__main__":
    unittest.main()
