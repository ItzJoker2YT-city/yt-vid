"""Tests for the tabbed Admin panel (v2.2.0).

Covers site customization + public effects, API key management, the Rust
gateway proxy + loopback internal API, queue monitor, library cache jobs,
logs/activity, admin password management and the new admin endpoints' guards.
No network access is required.
"""
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ["DISABLE_BACKGROUND_JOBS"] = "1"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import admin_auth  # noqa: E402
import admin_log  # noqa: E402
import admin_routes  # noqa: E402
import api_keys  # noqa: E402
import app as app_module  # noqa: E402
import config  # noqa: E402
import engine  # noqa: E402
import site_settings  # noqa: E402

ADMIN_PW = "test-admin-pw"
INTERNAL_TOKEN = "t" * 48


class _AdminEnvMixin:
    """Isolate every runtime file the admin panel writes into a temp dir."""

    _PATHS = (
        "SITE_SETTINGS_FILE", "ADMIN_AUTH_FILE", "ADMIN_ACTIVITY_FILE",
        "API_KEYS_FILE", "API_USAGE_FILE", "LOG_FILE",
        "YT_AUTH_COOKIE_FILE", "YT_AUTH_STATE_FILE", "YTDLP_COOKIES_FILE",
        "ADMIN_PASSWORD", "SITE_PASSWORD", "API_INTERNAL_TOKEN",
        "PUBLIC_API_UPSTREAM", "DEFAULT_QUALITY", "SESSION_COOKIE_SECURE",
    )

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="yt-admin-tabs-")
        self._orig = {k: getattr(config, k) for k in self._PATHS}
        config.SITE_SETTINGS_FILE = os.path.join(self._tmp, "site_settings.json")
        config.ADMIN_AUTH_FILE = os.path.join(self._tmp, "admin_auth.json")
        config.ADMIN_ACTIVITY_FILE = os.path.join(self._tmp, "admin_activity.json")
        config.API_KEYS_FILE = os.path.join(self._tmp, "api_keys.json")
        config.API_USAGE_FILE = os.path.join(self._tmp, "api_usage.json")
        config.LOG_FILE = os.path.join(self._tmp, "app.log")
        config.YT_AUTH_COOKIE_FILE = os.path.join(self._tmp, "yt_cookies.txt")
        config.YT_AUTH_STATE_FILE = os.path.join(self._tmp, "yt_auth_state.json")
        config.YTDLP_COOKIES_FILE = os.path.join(self._tmp, "missing-cookies.txt")
        config.ADMIN_PASSWORD = ADMIN_PW
        config.SITE_PASSWORD = ""
        config.API_INTERNAL_TOKEN = INTERNAL_TOKEN
        config.PUBLIC_API_UPSTREAM = "http://127.0.0.1:8090"
        config.DEFAULT_QUALITY = "320"
        config.SESSION_COOKIE_SECURE = False
        app_module._ADMIN_FAILS.clear()
        self.client = app_module.app.test_client()

    def tearDown(self):
        # Stop anything a cache-job test may still be running.
        deadline = time.time() + 5
        while time.time() < deadline:
            with admin_routes._CACHE_JOBS_LOCK:
                if not any(j.get("running") for j in admin_routes._CACHE_JOBS.values()):
                    break
            time.sleep(0.02)
        for key, value in self._orig.items():
            setattr(config, key, value)
        app_module._ADMIN_FAILS.clear()
        shutil.rmtree(self._tmp, ignore_errors=True)

    def login(self, client=None, password=ADMIN_PW):
        client = client or self.client
        r = client.post("/api/admin/login", json={"password": password})
        self.assertEqual(r.status_code, 200, r.data[:200])
        return r

    def internal_headers(self, **extra):
        headers = {"X-Internal-Token": INTERNAL_TOKEN, "X-Api-Key-Id": "key_test"}
        headers.update(extra)
        return headers


# ─── Guard coverage ─────────────────────────────────────────────────────────
ADMIN_GET_ENDPOINTS = (
    "/api/admin/overview", "/api/admin/settings", "/api/admin/api-keys",
    "/api/admin/api-status", "/api/admin/queue", "/api/admin/cache",
    "/api/admin/logs", "/api/admin/security",
)
ADMIN_POST_ENDPOINTS = (
    ("/api/admin/settings/reset", {}),
    ("/api/admin/api-keys", {"name": "x"}),
    ("/api/admin/queue/clear-finished", {}),
    ("/api/admin/cache/refresh/start", {"pages": 1}),
    ("/api/admin/logs/activity/clear", {}),
    ("/api/admin/password", {"current_password": "a", "new_password": "b"}),
    ("/api/admin/password/reset-env", {"current_password": "a"}),
    ("/api/admin/sessions/revoke", {"password": "a"}),
)


class GuardTests(_AdminEnvMixin, unittest.TestCase):
    def test_every_admin_endpoint_requires_login(self):
        for path in ADMIN_GET_ENDPOINTS:
            self.assertEqual(self.client.get(path).status_code, 401, path)
        for path, body in ADMIN_POST_ENDPOINTS:
            self.assertEqual(self.client.post(path, json=body).status_code, 401, path)
        self.assertEqual(self.client.put("/api/admin/settings", json={"site_name": "X"}).status_code, 401)
        self.assertEqual(self.client.patch("/api/admin/api-keys/key_x", json={}).status_code, 401)
        self.assertEqual(self.client.delete("/api/admin/api-keys/key_x").status_code, 401)
        self.assertEqual(self.client.post("/api/admin/queue/abc/cancel", json={}).status_code, 401)
        self.assertEqual(self.client.post("/api/admin/api-keys/key_x/revoke", json={}).status_code, 401)

    def test_locked_panel_returns_403_for_new_endpoints(self):
        config.ADMIN_PASSWORD = ""
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 403)
        self.assertEqual(self.client.get("/api/admin/settings").status_code, 403)
        self.assertEqual(self.client.get("/api/admin/api-keys").status_code, 403)
        self.assertEqual(self.client.post("/api/admin/password", json={}).status_code, 403)

    def test_admin_panel_renders_all_eight_tabs_when_authed(self):
        self.login()
        r = self.client.get("/admin")
        self.assertEqual(r.status_code, 200)
        html = r.data.decode("utf-8")
        for tab in ("overview", "connected", "api", "custom", "queue", "library", "logs", "security"):
            self.assertIn(f'data-atab="{tab}"', html, tab)
            self.assertIn(f'id="atab-{tab}"', html, tab)
        for label in ("Overview", "Connected", "API", "Custom", "Queue", "Library", "Logs", "Security"):
            self.assertIn(f">{label}</span>", html, label)
        # Existing YouTube connection markup is still present in the Connected tab.
        self.assertIn('id="yt-status-card"', html)
        self.assertIn('id="yt-cookie-form"', html)
        self.assertIn('id="custom-form"', html)
        self.assertIn('id="api-key-form"', html)
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")

    def test_login_page_does_not_leak_panel_markup(self):
        r = self.client.get("/admin")
        html = r.data.decode("utf-8")
        self.assertIn("Admin login", html)
        self.assertNotIn('id="atab-api"', html)
        self.assertNotIn("custom-form", html)

    def test_admin_responses_are_no_store(self):
        self.login()
        for path in ("/api/admin/overview", "/api/admin/settings", "/api/admin/api-keys",
                     "/api/admin/queue", "/api/admin/cache", "/api/admin/logs", "/api/admin/security"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertEqual(r.headers.get("Cache-Control"), "no-store", path)


# ─── Customization settings ─────────────────────────────────────────────────
class SiteSettingsTests(_AdminEnvMixin, unittest.TestCase):
    def test_get_returns_defaults_and_put_persists(self):
        self.login()
        r = self.client.get("/api/admin/settings")
        data = r.get_json()
        self.assertEqual(data["settings"]["site_name"], "YT Studio")
        self.assertIn("320", data["quality_options"])

        r = self.client.put("/api/admin/settings", json={"settings": {
            "site_name": "Joker Beats", "tagline": "Ghana + YouTube",
            "default_quality": "192", "default_dl_type": "video",
        }})
        self.assertEqual(r.status_code, 200)
        s = r.get_json()["settings"]
        self.assertEqual(s["site_name"], "Joker Beats")
        self.assertEqual(s["default_quality"], "192")
        self.assertEqual(config.DEFAULT_QUALITY, "192")
        self.assertIsNotNone(s["updated_at"])
        self.assertTrue(os.path.exists(config.SITE_SETTINGS_FILE))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(config.SITE_SETTINGS_FILE).st_mode), 0o600)
        # Stored as plain JSON, readable again on a fresh read.
        with open(config.SITE_SETTINGS_FILE, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["site_name"], "Joker Beats")

    def test_validation_rejects_bad_values(self):
        self.login()
        cases = [
            {"site_name": ""},
            {"site_name": "x" * 41},
            {"default_quality": "999"},
            {"default_dl_type": "gif"},
            {"announcement_type": "loud"},
            {"announcement_enabled": True, "announcement_text": ""},
            {"maintenance_enabled": True, "maintenance_text": "   "},
            {"maintenance_enabled": "maybe"},
        ]
        for body in cases:
            r = self.client.put("/api/admin/settings", json=body)
            self.assertEqual(r.status_code, 400, body)
            self.assertIn("error", r.get_json())

    def test_unknown_keys_are_ignored_and_reset_restores_defaults(self):
        self.login()
        r = self.client.put("/api/admin/settings", json={"site_name": "Mine", "bogus": "x"})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("bogus", r.get_json()["settings"])
        r = self.client.post("/api/admin/settings/reset", json={})
        self.assertEqual(r.get_json()["settings"]["site_name"], "YT Studio")
        self.assertEqual(config.DEFAULT_QUALITY, "320")

    def test_homepage_branding_banner_and_availability_are_rendered(self):
        self.login()
        self.client.put("/api/admin/settings", json={
            "site_name": "Joker Beats",
            "tagline": "Ghana + YouTube",
            "default_dl_type": "video",
            "announcement_enabled": True,
            "announcement_type": "success",
            "announcement_title": "New: 320 kbps",
            "announcement_text": "High quality audio is live.",
            "availability_title": "Heads up",
            "availability_text": "Custom note text.",
        })
        html = self.client.get("/").data.decode("utf-8")
        self.assertIn("Joker Beats", html)
        self.assertIn("Ghana + YouTube", html)
        self.assertIn("id=\"announcement-banner\"", html)
        self.assertIn("site-banner-success", html)
        self.assertIn("New: 320 kbps", html)
        self.assertIn("High quality audio is live.", html)
        self.assertIn("Heads up", html)
        self.assertIn("Custom note text.", html)
        self.assertIn('<option value="video" selected>', html)
        # The public settings endpoint mirrors the customization.
        pub = self.client.get("/api/settings").get_json()
        self.assertEqual(pub["site"]["site_name"], "Joker Beats")
        self.assertEqual(pub["default_quality"], "320")
        self.assertEqual(pub["site"]["announcement_text"], "High quality audio is live.")

    def test_availability_note_can_be_hidden_along_with_admin_link(self):
        self.login()
        self.client.put("/api/admin/settings", json={"availability_enabled": False})
        html = self.client.get("/").data.decode("utf-8")
        self.assertNotIn('id="availability-note"', html)
        # Re-enable but hide the admin link inside the note.
        self.client.put("/api/admin/settings", json={
            "availability_enabled": True, "availability_admin_link": False,
            "availability_title": "Note", "availability_text": "No link here.",
        })
        html = self.client.get("/").data.decode("utf-8")
        self.assertIn('id="availability-note"', html)
        note_start = html.index('id="availability-note"')
        note_end = html.index("</div>", note_start)
        self.assertNotIn('href="/admin"', html[note_start:note_end])
        self.assertIn("No link here.", html[note_start:note_end])

    def test_maintenance_mode_blocks_downloads_and_search_with_503(self):
        self.login()
        r = self.client.put("/api/admin/settings", json={
            "maintenance_enabled": True, "maintenance_title": "Back soon",
            "maintenance_text": "Updating the server.",
        })
        self.assertEqual(r.status_code, 200)
        for path, body in (("/api/download", {"urls": ["https://www.youtube.com/watch?v=jNQXAC9IVRw"]}),
                           ("/api/search", {"query": "test"}),
                           ("/api/artist-albums", {"artist": "test"})):
            r = self.client.post(path, json=body)
            self.assertEqual(r.status_code, 503, path)
            data = r.get_json()
            self.assertTrue(data.get("maintenance"))
            self.assertEqual(data["error"], "Updating the server.")
        self.assertTrue(self.client.get("/api/health").get_json()["maintenance"])
        html = self.client.get("/").data.decode("utf-8")
        self.assertIn("id=\"maintenance-banner\"", html)
        self.assertIn("Back soon", html)
        # The admin panel stays usable while the site is paused.
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 200)
        # Turning maintenance off restores normal guards (search is rate-limited, not 503).
        self.client.put("/api/admin/settings", json={"maintenance_enabled": False})
        self.assertFalse(self.client.get("/api/health").get_json()["maintenance"])
        html = self.client.get("/").data.decode("utf-8")
        self.assertNotIn("id=\"maintenance-banner\"", html)


# ─── Activity log ───────────────────────────────────────────────────────────
class ActivityLogTests(_AdminEnvMixin, unittest.TestCase):
    def test_admin_actions_are_audited(self):
        self.login()
        self.client.put("/api/admin/settings", json={"site_name": "Audit Me"})
        self.client.post("/api/admin/api-keys", json={"name": "bot"})
        r = self.client.get("/api/admin/logs?source=activity")
        self.assertEqual(r.status_code, 200)
        entries = r.get_json()["entries"]
        kinds = [e["kind"] for e in entries]
        self.assertIn("login", kinds)
        self.assertIn("settings", kinds)
        self.assertIn("api", kinds)
        # Newest first.
        self.assertEqual(entries[0]["kind"], "api")
        self.assertNotIn(ADMIN_PW, json.dumps(entries))

    def test_clear_activity(self):
        self.login()
        self.client.post("/api/admin/logs/activity/clear", json={})
        entries = self.client.get("/api/admin/logs?source=activity").get_json()["entries"]
        self.assertEqual(len(entries), 1)          # only the "activity log cleared" entry
        self.assertEqual(entries[0]["kind"], "security")

    def test_log_tail_and_mask_api_keys(self):
        with open(config.LOG_FILE, "w", encoding="utf-8") as f:
            for i in range(40):
                f.write(f"line {i} ok\n")
            f.write("leaked yts_live_0123456789abcdef0123 in a log line\n")
        self.login()
        r = self.client.get("/api/admin/logs?source=app&lines=10")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(data["source"], "app")
        self.assertIn("line 39 ok", "\n".join(data["lines"]))
        joined = "\n".join(data["lines"])
        self.assertNotIn("0123456789abcdef0123", joined)
        self.assertIn("yts_live_***", joined)
        self.assertLessEqual(len(data["lines"]), 10)

    def test_unknown_source_falls_back_to_app(self):
        self.login()
        r = self.client.get("/api/admin/logs?source=../../etc/passwd")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["source"], "app")


# ─── API keys ───────────────────────────────────────────────────────────────
class ApiKeyTests(_AdminEnvMixin, unittest.TestCase):
    def test_create_lists_only_safe_metadata_and_stores_hash(self):
        self.login()
        r = self.client.post("/api/admin/api-keys", json={
            "name": "Telegram bot", "rate_limit_per_min": 20,
            "rate_limit_per_day": 400, "max_urls": 3,
        })
        self.assertEqual(r.status_code, 200, r.data[:200])
        data = r.get_json()
        raw = data["key"]
        self.assertTrue(raw.startswith("yts_live_"))
        self.assertEqual(len(raw), len("yts_live_") + 40)
        meta = data["meta"]
        self.assertEqual(meta["name"], "Telegram bot")
        self.assertEqual(meta["rate_limit_per_min"], 20)
        self.assertEqual(meta["max_urls"], 3)
        self.assertTrue(meta["active"])
        self.assertTrue(meta["prefix"].startswith("yts_live_"))

        # Listing never returns the raw key or its hash.
        listing = self.client.get("/api/admin/api-keys").get_json()
        text = json.dumps(listing)
        self.assertNotIn(raw, text)
        self.assertNotIn(api_keys._hash_key(raw), text)
        self.assertEqual(listing["stats"]["active_keys"], 1)

        # Key file: hash only, private mode.
        with open(config.API_KEYS_FILE, encoding="utf-8") as f:
            stored = f.read()
        self.assertNotIn(raw, stored)
        self.assertIn(api_keys._hash_key(raw), stored)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(config.API_KEYS_FILE).st_mode), 0o600)

    def test_validation_errors(self):
        self.login()
        for body in ({"name": ""}, {"name": "x" * 41},
                     {"name": "ok", "rate_limit_per_min": 0},
                     {"name": "ok", "rate_limit_per_min": 601},
                     {"name": "ok", "rate_limit_per_day": 200000},
                     {"name": "ok", "max_urls": 26},
                     {"name": "ok", "rate_limit_per_min": "abc"}):
            r = self.client.post("/api/admin/api-keys", json=body)
            self.assertEqual(r.status_code, 400, body)
            self.assertIn("error", r.get_json())

    def test_update_limits_revoke_delete_lifecycle(self):
        self.login()
        created = self.client.post("/api/admin/api-keys", json={"name": "script"}).get_json()
        key_id = created["meta"]["id"]

        r = self.client.patch(f"/api/admin/api-keys/{key_id}", json={
            "rate_limit_per_min": 60, "rate_limit_per_day": 5000, "max_urls": 10,
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["meta"]["rate_limit_per_min"], 60)
        self.assertEqual(r.get_json()["meta"]["max_urls"], 10)
        self.assertEqual(self.client.patch(f"/api/admin/api-keys/{key_id}", json={"max_urls": 0}).status_code, 400)
        self.assertEqual(self.client.patch("/api/admin/api-keys/key_missing", json={"max_urls": 2}).status_code, 404)

        r = self.client.post(f"/api/admin/api-keys/{key_id}/revoke", json={})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["meta"]["active"])
        self.assertIsNotNone(r.get_json()["meta"]["revoked_at"])
        self.assertEqual(r.get_json()["stats"]["active_keys"], 0)
        self.assertEqual(r.get_json()["stats"]["revoked_keys"], 1)
        self.assertEqual(self.client.post("/api/admin/api-keys/key_missing/revoke", json={}).status_code, 404)

        r = self.client.delete(f"/api/admin/api-keys/{key_id}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["stats"]["total_keys"], 0)
        self.assertEqual(self.client.delete(f"/api/admin/api-keys/{key_id}").status_code, 404)

    def test_usage_stats_are_reported(self):
        self.login()
        created = self.client.post("/api/admin/api-keys", json={"name": "stats"}).get_json()
        key_id = created["meta"]["id"]
        today = api_keys._today_epoch()
        with open(config.API_USAGE_FILE, "w", encoding="utf-8") as f:
            json.dump({"keys": {key_id: {"day_epoch": today, "day_count": 7, "total": 42,
                                         "last_used_at": int(time.time())}}}, f)
        listing = self.client.get("/api/admin/api-keys").get_json()
        self.assertEqual(listing["stats"]["requests_today"], 7)
        self.assertEqual(listing["stats"]["requests_total"], 42)
        key = listing["keys"][0]
        self.assertEqual(key["usage"]["today"], 7)
        self.assertEqual(key["usage"]["total"], 42)
        self.assertIsNotNone(key["usage"]["last_used_at"])
        # Old day counters reset to 0 "today" but keep the total.
        with open(config.API_USAGE_FILE, "w", encoding="utf-8") as f:
            json.dump({"keys": {key_id: {"day_epoch": today - 3, "day_count": 50, "total": 42}}}, f)
        key = self.client.get("/api/admin/api-keys").get_json()["keys"][0]
        self.assertEqual(key["usage"]["today"], 0)
        self.assertEqual(key["usage"]["total"], 42)

    def test_key_limit_enforced(self):
        self.login()
        with mock.patch.object(api_keys, "MAX_KEYS", 2):
            for name in ("one", "two"):
                self.assertEqual(self.client.post("/api/admin/api-keys", json={"name": name}).status_code, 200)
            self.assertEqual(self.client.post("/api/admin/api-keys", json={"name": "three"}).status_code, 400)


# ─── Internal API for the Rust gateway ──────────────────────────────────────
class InternalApiTests(_AdminEnvMixin, unittest.TestCase):
    def test_requires_token_and_correct_value(self):
        r = self.client.get("/api/_internal/v1/stats")
        self.assertEqual(r.status_code, 403)
        r = self.client.get("/api/_internal/v1/stats", headers={"X-Internal-Token": "wrong"})
        self.assertEqual(r.status_code, 403)

    def test_disabled_when_token_not_configured(self):
        config.API_INTERNAL_TOKEN = ""
        r = self.client.get("/api/_internal/v1/stats", headers=self.internal_headers())
        self.assertEqual(r.status_code, 503)

    def test_rejects_non_loopback_clients(self):
        r = self.client.get("/api/_internal/v1/stats",
                            headers=self.internal_headers(),
                            environ_base={"REMOTE_ADDR": "203.0.113.9"})
        self.assertEqual(r.status_code, 403)
        r = self.client.get("/api/_internal/v1/stats", headers=self.internal_headers())
        self.assertEqual(r.status_code, 200)

    def test_stats_payload(self):
        self.login()
        self.client.put("/api/admin/settings", json={"site_name": "API Site"})
        r = self.client.get("/api/_internal/v1/stats", headers=self.internal_headers())
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(data["site_name"], "API Site")
        self.assertEqual(data["version"], config.VERSION)
        self.assertFalse(data["maintenance"])
        for key in ("queue_size", "queue_max", "cache_songs", "youtube_connected"):
            self.assertIn(key, data)

    def test_download_validates_youtube_urls_and_options(self):
        for body in (
            {},
            {"url": "https://example.com/watch?v=abc"},
            {"url": "ftp://youtube.com/watch?v=abc"},
            {"url": "https://www.youtube.com/watch?v=jNQXAC9IVRw", "format": "gif"},
            {"url": "https://www.youtube.com/watch?v=jNQXAC9IVRw", "quality": "999"},
            {"url": "https://www.youtube.com/watch?v=jNQXAC9IVRw", "trim_start": "abc"},
            {"url": "https://youtube.com.evil.example/watch?v=abc"},
        ):
            r = self.client.post("/api/_internal/v1/download", json=body, headers=self.internal_headers())
            self.assertEqual(r.status_code, 400, body)

    def test_download_creates_task_owned_by_api_key(self):
        started = {}

        class FakeTask:
            def __init__(self, client):
                self.id = "api-task1"
                self.client_id = client
                self.title = "Test Video"

            def to_dict(self):
                return {"id": self.id, "status": "queued", "title": self.title, "client_id": self.client_id}

        def fake_start(url, quality=None, trim_start=None, trim_end=None, dl_type="audio"):
            client = engine.current_client.get()
            started.update({"url": url, "quality": quality, "dl_type": dl_type, "client": client})
            return [FakeTask(client)]

        with mock.patch.object(engine, "start_download", side_effect=fake_start):
            r = self.client.post("/api/_internal/v1/download", json={
                "url": "https://youtu.be/jNQXAC9IVRw", "format": "audio", "quality": "192",
                "trim_start": "00:10", "trim_end": "00:40",
            }, headers=self.internal_headers())
        self.assertEqual(r.status_code, 200, r.data[:200])
        data = r.get_json()
        self.assertTrue(data["success"])
        self.assertEqual(data["task_id"], "api-task1")
        self.assertEqual(started["quality"], "192")
        self.assertEqual(started["dl_type"], "audio")
        self.assertEqual(started["client"], "api:key_test")

    def test_download_blocked_during_maintenance(self):
        self.login()
        self.client.put("/api/admin/settings", json={"maintenance_enabled": True, "maintenance_text": "Paused."})
        r = self.client.post("/api/_internal/v1/download", json={"url": "https://youtu.be/jNQXAC9IVRw"},
                             headers=self.internal_headers())
        self.assertEqual(r.status_code, 503)
        self.assertTrue(r.get_json().get("maintenance"))
        r = self.client.post("/api/_internal/v1/search", json={"query": "test"}, headers=self.internal_headers())
        self.assertEqual(r.status_code, 503)

    def test_task_lookup_is_scoped_to_the_api_key(self):
        task = engine.DownloadTask("https://youtu.be/jNQXAC9IVRw", self._tmp, "320")
        task.id = "owned01"
        task.client_id = "api:key_a"
        engine.active_downloads[task.id] = task
        try:
            r = self.client.get("/api/_internal/v1/tasks/owned01", headers=self.internal_headers())
            self.assertEqual(r.status_code, 404)
            r = self.client.get("/api/_internal/v1/tasks/owned01",
                                headers=self.internal_headers(**{"X-Api-Key-Id": "key_a"}))
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["task"]["id"], "owned01")
        finally:
            engine.active_downloads.pop(task.id, None)

    def test_search_and_info_validation(self):
        r = self.client.post("/api/_internal/v1/search", json={"query": "  "}, headers=self.internal_headers())
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/_internal/v1/info", json={"url": "not a url"}, headers=self.internal_headers())
        self.assertEqual(r.status_code, 400)
        with mock.patch.object(engine, "search_youtube", return_value=[{"id": "x", "title": "T"}]) as mocked:
            r = self.client.post("/api/_internal/v1/search", json={"query": "lofi", "max_results": 500},
                                 headers=self.internal_headers())
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["results"][0]["id"], "x")
            self.assertEqual(mocked.call_args.kwargs.get("max_results"), 20)
        with mock.patch.object(engine, "probe_url", return_value={"is_playlist": False, "title": "T"}):
            r = self.client.post("/api/_internal/v1/info", json={"url": "https://youtu.be/jNQXAC9IVRw"},
                                 headers=self.internal_headers())
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["info"]["title"], "T")


# ─── /api/v1 proxy → Rust gateway ───────────────────────────────────────────
class _FakeGatewayResponse:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {"service": "ytvid-api"}
        self.content = json.dumps(self._body).encode("utf-8")
        self.headers = {"Content-Type": "application/json", **(headers or {})}


class PublicApiProxyTests(_AdminEnvMixin, unittest.TestCase):
    def test_proxy_forwards_request_and_relays_headers(self):
        captured = {}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            captured.update({"method": method, "url": url, "data": data, "headers": headers})
            return _FakeGatewayResponse(200, {"key": {"id": "key_1"}}, {
                "X-RateLimit-Limit-Minute": "30",
                "X-RateLimit-Remaining-Minute": "29",
                "Retry-After": "12",
            })

        with mock.patch.object(admin_routes._requests, "request", side_effect=fake_request):
            r = self.client.get("/api/v1/me?x=1",
                                headers={"Authorization": "Bearer yts_live_secret", "X-Other": "nope"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"key": {"id": "key_1"}})
        self.assertEqual(captured["method"], "GET")
        self.assertEqual(captured["url"], "http://127.0.0.1:8090/v1/me?x=1")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer yts_live_secret")
        self.assertNotIn("X-Other", captured["headers"])
        self.assertEqual(r.headers.get("X-RateLimit-Remaining-Minute"), "29")
        self.assertEqual(r.headers.get("Retry-After"), "12")
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")

    def test_proxy_post_body_and_error_status_pass_through(self):
        captured = {}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            captured.update({"method": method, "url": url, "data": data, "headers": headers})
            return _FakeGatewayResponse(429, {"error": "Rate limit reached"})

        with mock.patch.object(admin_routes._requests, "request", side_effect=fake_request):
            r = self.client.post("/api/v1/download", json={"url": "https://youtu.be/x"},
                                 headers={"X-API-Key": "yts_live_secret"})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.get_json()["error"], "Rate limit reached")
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["url"], "http://127.0.0.1:8090/v1/download")
        self.assertEqual(captured["headers"]["X-API-Key"], "yts_live_secret")
        self.assertEqual(json.loads(captured["data"]), {"url": "https://youtu.be/x"})

    def test_proxy_returns_503_when_gateway_is_down(self):
        with mock.patch.object(admin_routes._requests, "request",
                               side_effect=admin_routes._requests.ConnectionError("refused")):
            r = self.client.get("/api/v1/me")
        self.assertEqual(r.status_code, 503)
        self.assertIn("error", r.get_json())

    def test_proxy_503_when_not_configured(self):
        config.PUBLIC_API_UPSTREAM = ""
        r = self.client.get("/api/v1/me")
        self.assertEqual(r.status_code, 503)

    def test_api_v1_is_open_path_but_internal_api_needs_token(self):
        config.SITE_PASSWORD = "site-secret"
        try:
            with mock.patch.object(admin_routes._requests, "request",
                                   return_value=_FakeGatewayResponse(401, {"error": "API key required"})):
                r = self.client.get("/api/v1/me")
            self.assertEqual(r.status_code, 401)       # reached the gateway, not site-password 401
            self.assertEqual(r.get_json()["error"], "API key required")
            self.assertEqual(self.client.get("/api/_internal/v1/stats").status_code, 403)
            self.assertEqual(self.client.get("/api/settings").status_code, 200)
        finally:
            config.SITE_PASSWORD = ""


# ─── Queue monitor ──────────────────────────────────────────────────────────
class QueueAdminTests(_AdminEnvMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.login()
        self.t1 = engine.DownloadTask("https://youtu.be/aaa", self._tmp, "320")
        self.t1.title = "Running One"
        self.t1.status = "downloading"
        self.t1.progress = 42.5
        self.t1.client_id = "client-run"
        self.t2 = engine.DownloadTask("https://youtu.be/bbb", self._tmp, "192")
        self.t2.title = "Finished Two"
        self.t2.status = "done"
        self.t2.client_id = "client-done"
        engine.active_downloads[self.t1.id] = self.t1
        engine.active_downloads[self.t2.id] = self.t2

    def tearDown(self):
        for t in (self.t1, self.t2):
            engine.active_downloads.pop(t.id, None)
        super().tearDown()

    def test_queue_lists_all_visitors_tasks(self):
        r = self.client.get("/api/admin/queue")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        ids = {t["id"] for t in data["tasks"]}
        self.assertIn(self.t1.id, ids)
        self.assertIn(self.t2.id, ids)
        self.assertGreaterEqual(data["summary"]["total_tracked"], 2)
        self.assertEqual(data["summary"]["counts"].get("downloading", 0), 1)
        self.assertIn("max_concurrent", data["summary"])

    def test_cancel_and_remove_actions(self):
        r = self.client.post(f"/api/admin/queue/{self.t1.id}/cancel", json={})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(self.t1._cancel_event.is_set())
        self.assertEqual(r.get_json()["task"]["status"], "error")
        self.assertIn("Cancelled", r.get_json()["task"]["error_message"] or "")
        self.assertEqual(self.client.post(f"/api/admin/queue/{self.t1.id}/bogus", json={}).status_code, 400)
        self.assertEqual(self.client.post("/api/admin/queue/doesnotexist/cancel", json={}).status_code, 404)
        r = self.client.post(f"/api/admin/queue/{self.t2.id}/remove", json={})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(self.t2.id, engine.active_downloads)
        self.assertEqual(self.client.post(f"/api/admin/queue/{self.t2.id}/remove", json={}).status_code, 404)

    def test_clear_finished_only_removes_fileless_done_tasks(self):
        with open(os.path.join(self._tmp, "keep.mp3"), "wb") as f:
            f.write(b"x")
        self.t2.filepath = os.path.join(self._tmp, "keep.mp3")
        r = self.client.post("/api/admin/queue/clear-finished", json={})
        self.assertEqual(r.status_code, 200)
        self.assertIn(self.t1.id, engine.active_downloads)       # still active → kept
        self.assertIn(self.t2.id, engine.active_downloads)       # has a file → kept
        self.assertEqual(r.get_json()["removed"], 0)

        self.t2.filepath = ""
        self.t2.status = "done"
        r = self.client.post("/api/admin/queue/clear-finished", json={})
        self.assertEqual(r.get_json()["removed"], 1)
        self.assertNotIn(self.t2.id, engine.active_downloads)


# ─── Library cache jobs ─────────────────────────────────────────────────────
class LibraryAdminTests(_AdminEnvMixin, unittest.TestCase):
    def test_cache_status_payload(self):
        self.login()
        with mock.patch.object(admin_routes, "get_total_songs", return_value=12), \
                mock.patch.object(admin_routes, "get_total_pages", return_value=2), \
                mock.patch.object(admin_routes.cache_db, "load_cache",
                                  return_value={"songs": [{"page_url": "u"}], "last_updated": "2026-12-25T00:00:00"}):
            r = self.client.get("/api/admin/cache")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(data["cache"]["songs"], 1)
        self.assertEqual(data["total_songs"], 12)
        self.assertEqual(data["total_pages"], 2)
        self.assertIn("jobs", data)
        self.assertIn("mp3_blocked", data)

    def test_unknown_job_and_bad_arguments(self):
        self.login()
        self.assertEqual(self.client.post("/api/admin/cache/nope/start", json={}).status_code, 404)
        self.assertEqual(self.client.post("/api/admin/cache/refresh/start", json={"pages": 0}).status_code, 400)
        self.assertEqual(self.client.post("/api/admin/cache/refresh/start", json={"pages": "x"}).status_code, 400)
        self.assertEqual(self.client.post("/api/admin/cache/deep/start", json={"pages": 500}).status_code, 400)
        self.assertEqual(self.client.post("/api/admin/cache/mp3/start", json={"limit": 0}).status_code, 400)

    def test_refresh_job_runs_and_reports_result(self):
        self.login()
        admin_routes._CACHE_JOBS.clear()
        with mock.patch.object(admin_routes, "build_cache", return_value={"songs": [1, 2, 3]}):
            r = self.client.post("/api/admin/cache/refresh/start", json={"pages": 2})
            self.assertEqual(r.status_code, 202)
            self.assertTrue(r.get_json()["started"])
            job = r.get_json()["job"]
            self.assertTrue(job["running"])
            deadline = time.time() + 5
            result = None
            while time.time() < deadline:
                with admin_routes._CACHE_JOBS_LOCK:
                    cur = dict(admin_routes._CACHE_JOBS.get("refresh") or {})
                if not cur.get("running"):
                    result = cur
                    break
                time.sleep(0.02)
        self.assertIsNotNone(result)
        self.assertTrue(result["ok"])
        self.assertIn("3 total songs", result["message"])
        self.assertIsNotNone(result["finished_at"])

    def test_failed_job_reports_error(self):
        self.login()
        admin_routes._CACHE_JOBS.clear()

        def boom(**kwargs):
            raise RuntimeError("archive unreachable")

        with mock.patch.object(admin_routes, "fill_missing_mp3s", side_effect=boom):
            r = self.client.post("/api/admin/cache/mp3/start", json={"limit": 5})
            self.assertEqual(r.status_code, 202)
            deadline = time.time() + 5
            while time.time() < deadline:
                with admin_routes._CACHE_JOBS_LOCK:
                    cur = dict(admin_routes._CACHE_JOBS.get("mp3") or {})
                if not cur.get("running"):
                    break
                time.sleep(0.02)
        self.assertFalse(cur.get("ok"))
        self.assertIn("archive unreachable", cur.get("message", ""))

    def test_same_job_cannot_run_twice(self):
        self.login()
        admin_routes._CACHE_JOBS.clear()
        gate = threading.Event()
        started = threading.Event()

        def slow(**kwargs):
            started.set()
            gate.wait(timeout=3)
            return 1

        try:
            with mock.patch.object(admin_routes, "fill_missing_mp3s", side_effect=slow):
                first = self.client.post("/api/admin/cache/mp3/start", json={"limit": 1})
                self.assertEqual(first.status_code, 202)
                started.wait(timeout=2)
                second = self.client.post("/api/admin/cache/mp3/start", json={"limit": 1})
                self.assertEqual(second.status_code, 409)
        finally:
            gate.set()


# ─── Security tab: password management ─────────────────────────────────────
class SecurityAdminTests(_AdminEnvMixin, unittest.TestCase):
    def test_status_payload(self):
        self.login()
        r = self.client.get("/api/admin/security")
        self.assertEqual(r.status_code, 200)
        sec = r.get_json()["security"]
        self.assertEqual(sec["source"], "env")
        self.assertFalse(sec["locked"])
        self.assertTrue(sec["env_password_available"])
        self.assertEqual(sec["min_length"], admin_auth.MIN_PASSWORD_LEN)
        self.assertEqual(sec["download_dir"], config.DEFAULT_DOWNLOAD_DIR)
        self.assertIn("internal_token_configured", sec)

    def test_change_password_requires_correct_current_and_strong_new(self):
        self.login()
        r = self.client.post("/api/admin/password", json={"current_password": "wrong", "new_password": "NewPassw0rd!"})
        self.assertEqual(r.status_code, 403)
        for weak in ("short1a", "allletterspassword", "1234567890123", " password12345 ", "password123"):
            r = self.client.post("/api/admin/password", json={"current_password": ADMIN_PW, "new_password": weak})
            self.assertEqual(r.status_code, 400, weak)
        self.assertFalse(os.path.exists(config.ADMIN_AUTH_FILE))

    def test_password_change_persists_hash_invalidates_other_sessions_and_resets(self):
        client_b = app_module.app.test_client()
        self.login(self.client)
        self.login(client_b)
        # Both sessions work now.
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 200)
        self.assertEqual(client_b.get("/api/admin/overview").status_code, 200)

        r = self.client.post("/api/admin/password", json={
            "current_password": ADMIN_PW, "new_password": "FreshPassw0rd2026",
        })
        self.assertEqual(r.status_code, 200, r.data[:200])
        sec = r.get_json()["security"]
        self.assertEqual(sec["source"], "panel")
        self.assertTrue(sec["env_password_available"])
        # Stored as PBKDF2, never plaintext.
        with open(config.ADMIN_AUTH_FILE, encoding="utf-8") as f:
            stored = f.read()
        self.assertNotIn("FreshPassw0rd2026", stored)
        rec = json.loads(stored)["password"]
        self.assertEqual(rec["algo"], "pbkdf2_sha256")
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(config.ADMIN_AUTH_FILE).st_mode), 0o600)

        # This session was kept in sync; the other one is signed out.
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 200)
        self.assertEqual(client_b.get("/api/admin/overview").status_code, 401)

        # Old env password no longer works; the new password does.
        fresh = app_module.app.test_client()
        self.assertEqual(fresh.post("/api/admin/login", json={"password": ADMIN_PW}).status_code, 401)
        self.login(fresh, "FreshPassw0rd2026")
        self.assertEqual(fresh.get("/api/admin/overview").status_code, 200)

        # Reset to the env password requires the (current) panel password.
        self.assertEqual(self.client.post("/api/admin/password/reset-env",
                                          json={"current_password": ADMIN_PW}).status_code, 403)
        r = self.client.post("/api/admin/password/reset-env", json={"current_password": "FreshPassw0rd2026"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["security"]["source"], "env")
        self.login(fresh, ADMIN_PW)
        self.assertEqual(fresh.post("/api/admin/login", json={"password": "FreshPassw0rd2026"}).status_code, 401)

    def test_reset_to_env_unavailable_without_env_password(self):
        self.login()
        self.client.post("/api/admin/password", json={"current_password": ADMIN_PW, "new_password": "FreshPassw0rd2026"})
        config.ADMIN_PASSWORD = ""
        r = self.client.post("/api/admin/password/reset-env", json={"current_password": "FreshPassw0rd2026"})
        self.assertEqual(r.status_code, 400)
        # Panel-saved password keeps working with no env password at all.
        other = app_module.app.test_client()
        self.login(other, "FreshPassw0rd2026")
        self.assertEqual(other.get("/api/admin/overview").status_code, 200)

    def test_revoke_other_sessions(self):
        client_b = app_module.app.test_client()
        self.login(self.client)
        self.login(client_b)
        r = self.client.post("/api/admin/sessions/revoke", json={"password": "wrong"})
        self.assertEqual(r.status_code, 403)
        r = self.client.post("/api/admin/sessions/revoke", json={"password": ADMIN_PW})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 200)
        self.assertEqual(client_b.get("/api/admin/overview").status_code, 401)

    def test_logout_clears_session(self):
        self.login()
        self.assertEqual(self.client.post("/api/admin/logout", json={}).status_code, 200)
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 401)


# ─── Overview payload ───────────────────────────────────────────────────────
class OverviewTests(_AdminEnvMixin, unittest.TestCase):
    def test_overview_shape(self):
        self.login()
        r = self.client.get("/api/admin/overview")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        for key in ("version", "uptime_seconds", "site", "youtube", "queue", "cache",
                    "api", "security", "activity", "system"):
            self.assertIn(key, d, key)
        self.assertEqual(d["api"]["service"]["upstream"], "http://127.0.0.1:8090")
        self.assertTrue(d["api"]["internal_token_configured"])
        self.assertIn("keys", d["api"])
        self.assertIn("proxy_routes", d["system"])
        self.assertIn("ytdlp_cookiefile", d["system"])
        self.assertGreaterEqual(d["uptime_seconds"], 0)

    def test_rust_service_probe_uses_health_and_flags_missing_token(self):
        self.login()
        class FakeResp:
            status_code = 200
            headers = {"content-type": "application/json"}

            def json(self):
                return {"service": "ytvid-api", "configured": False}

        with mock.patch.object(admin_routes._requests, "get", return_value=FakeResp()):
            r = self.client.get("/api/admin/api-status")
        self.assertEqual(r.status_code, 200)
        svc = r.get_json()["service"]
        self.assertTrue(svc["ok"])
        self.assertFalse(svc["configured"])
        self.assertIn("token not configured", svc["detail"])

    def test_rust_service_probe_down(self):
        self.login()
        with mock.patch.object(admin_routes._requests, "get",
                               side_effect=admin_routes._requests.ConnectionError("refused")):
            r = self.client.get("/api/admin/api-status")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["service"]["ok"])


if __name__ == "__main__":
    unittest.main()
