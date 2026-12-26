"""Tests for the Admin panel's shared YouTube account connection.

Covers cookie parsing/storage (yt_auth), engine jar integration and the
/admin + /api/admin/* routes. No network access is required.
"""
import json
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ["DISABLE_BACKGROUND_JOBS"] = "1"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as app_module  # noqa: E402
import config  # noqa: E402
import engine  # noqa: E402
import yt_auth  # noqa: E402

FUTURE = int(time.time()) + 86400 * 30
PAST = int(time.time()) - 86400

NETSCAPE_SAMPLE = "\n".join([
    "# Netscape HTTP Cookie File",
    ".youtube.com\tTRUE\t/\tTRUE\t{f}\t__Secure-1PSID\tSECRET-PSID-VALUE".format(f=FUTURE),
    "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t{f}\tLOGIN_INFO\tSECRET-LOGIN-INFO".format(f=FUTURE),
    ".google.com\tTRUE\t/\tTRUE\t{f}\tSAPISID\tSECRET-SAPISID".format(f=FUTURE),
    ".example.com\tTRUE\t/\tFALSE\t{f}\teviltracker\tnope".format(f=FUTURE),
    ".youtube.com\tTRUE\t/\tTRUE\t{f}\tPREF\tf6=40000000".format(f=FUTURE),
]) + "\n"

JSON_SAMPLE = json.dumps([
    {"name": "__Secure-3PSID", "value": "secret-3psid", "domain": ".youtube.com",
     "path": "/", "secure": True, "httpOnly": True, "expirationDate": FUTURE},
    {"name": "PREF", "value": "f6=1", "domain": ".youtube.com", "secure": True},
    {"name": "other", "value": "x", "domain": ".tracker.example"},
])


class _TempCookieMixin:
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="yt-auth-test-")
        self._orig = {
            "YT_AUTH_COOKIE_FILE": config.YT_AUTH_COOKIE_FILE,
            "YT_AUTH_STATE_FILE": config.YT_AUTH_STATE_FILE,
            "YTDLP_COOKIES_FILE": config.YTDLP_COOKIES_FILE,
            "ADMIN_PASSWORD": config.ADMIN_PASSWORD,
            "SITE_PASSWORD": config.SITE_PASSWORD,
            "ADMIN_AUTH_FILE": config.ADMIN_AUTH_FILE,
        }
        config.YT_AUTH_COOKIE_FILE = os.path.join(self._tmp, "yt_cookies.txt")
        config.YT_AUTH_STATE_FILE = os.path.join(self._tmp, "yt_auth_state.json")
        config.YTDLP_COOKIES_FILE = os.path.join(self._tmp, "missing-cookies.txt")
        config.ADMIN_AUTH_FILE = os.path.join(self._tmp, "admin_auth.json")
        app_module._ADMIN_FAILS.clear()

    def tearDown(self):
        for key, value in self._orig.items():
            setattr(config, key, value)
        app_module._ADMIN_FAILS.clear()
        shutil.rmtree(self._tmp, ignore_errors=True)


class YtAuthParsingTests(_TempCookieMixin, unittest.TestCase):
    def test_netscape_filters_domains_and_keeps_httponly(self):
        cookies = yt_auth.parse_cookies(NETSCAPE_SAMPLE)
        names = {c["name"] for c in cookies}
        self.assertIn("__Secure-1PSID", names)
        self.assertIn("LOGIN_INFO", names)
        self.assertIn("SAPISID", names)
        self.assertNotIn("eviltracker", names)
        login = next(c for c in cookies if c["name"] == "LOGIN_INFO")
        self.assertTrue(login["httponly"])
        self.assertEqual(login["domain"], ".youtube.com")

    def test_json_export_parsed_and_foreign_domains_dropped(self):
        cookies = yt_auth.parse_cookies(JSON_SAMPLE)
        names = {c["name"] for c in cookies}
        self.assertEqual(names, {"__Secure-3PSID", "PREF"})

    def test_cookie_header_parsed(self):
        cookies = yt_auth.parse_cookies("Cookie: __Secure-1PSID=abc123; PREF=f6=40000000")
        names = {c["name"] for c in cookies}
        self.assertIn("__Secure-1PSID", names)
        self.assertIn("PREF", names)
        pref = next(c for c in cookies if c["name"] == "PREF")
        self.assertEqual(pref["value"], "f6=40000000")

    def test_garbage_and_empty_return_no_cookies(self):
        self.assertEqual(yt_auth.parse_cookies(""), [])
        self.assertEqual(yt_auth.parse_cookies("hello world"), [])
        self.assertEqual(yt_auth.parse_cookies("<html>nope</html>"), [])

    def test_oversized_payload_rejected(self):
        with self.assertRaises(ValueError):
            yt_auth.parse_cookies("x" * (yt_auth.MAX_RAW_BYTES + 10))

    def test_save_status_and_clear(self):
        with self.assertRaises(ValueError):
            yt_auth.save_cookies("not cookies at all")

        st = yt_auth.save_cookies(NETSCAPE_SAMPLE, label="alt-1", source="paste")
        self.assertTrue(st["connected"])
        self.assertTrue(st["signed_in_cookies"])
        self.assertFalse(st["cookies_expired"])
        self.assertEqual(st["account_label"], "alt-1")
        self.assertEqual(st["cookie_count"], 4)  # eviltracker dropped
        self.assertTrue(os.path.isfile(config.YT_AUTH_COOKIE_FILE))

        # Cookie values must never leak through any status payload.
        dumped = json.dumps(st) + json.dumps(yt_auth.public_status())
        self.assertNotIn("SECRET-PSID-VALUE", dumped)
        self.assertNotIn("SECRET-LOGIN-INFO", dumped)

        with open(config.YT_AUTH_COOKIE_FILE, "r", encoding="utf-8") as f:
            saved = f.read()
        self.assertIn("Netscape HTTP Cookie File", saved)
        self.assertIn("#HttpOnly_.youtube.com", saved)
        self.assertNotIn("eviltracker", saved)

        if os.name != "nt":
            mode = stat.S_IMODE(os.stat(config.YT_AUTH_COOKIE_FILE).st_mode)
            self.assertEqual(mode, 0o600)

        # Public status is summarized and non-sensitive.
        pub = yt_auth.public_status()
        self.assertTrue(pub["connected"])
        self.assertTrue(pub["signed_in"])
        self.assertNotIn("events", pub)
        self.assertNotIn("cookie_count", pub)

        st2 = yt_auth.clear()
        self.assertFalse(st2["connected"])
        self.assertFalse(os.path.exists(config.YT_AUTH_COOKIE_FILE))
        self.assertFalse(yt_auth.status()["connected"])

    def test_expired_signin_cookie_flagged(self):
        expired = NETSCAPE_SAMPLE.replace(str(FUTURE), str(PAST))
        st = yt_auth.save_cookies(expired)
        self.assertTrue(st["connected"])
        self.assertTrue(st["cookies_expired"])
        self.assertFalse(st["signed_in_cookies"])

    def test_anonymous_cookie_only(self):
        anon = ".youtube.com\tTRUE\t/\tTRUE\t{f}\tPREF\tf6=40000000\n".format(f=FUTURE)
        st = yt_auth.save_cookies(anon)
        self.assertTrue(st["connected"])
        self.assertFalse(st["signed_in_cookies"])
        self.assertFalse(st["cookies_expired"])

    def test_verification_recorded_in_status_and_events(self):
        yt_auth.save_cookies(NETSCAPE_SAMPLE)
        yt_auth.record_verification({"ok": True, "message": "YouTube accepted", "video_title": "Test"})
        st = yt_auth.status()
        self.assertEqual(st["last_verification"]["ok"], True)
        self.assertIsNotNone(st["last_verified_at"])
        self.assertEqual(st["events"][-1]["kind"], "verified")
        self.assertTrue(st["events"][-1]["ok"])


class EngineCookieTests(_TempCookieMixin, unittest.TestCase):
    def test_managed_jar_takes_priority_over_env_file(self):
        legacy = os.path.join(self._tmp, "legacy-cookies.txt")
        with open(legacy, "w", encoding="utf-8") as f:
            f.write(NETSCAPE_SAMPLE)
        config.YTDLP_COOKIES_FILE = legacy
        self.assertEqual(engine._resolve_cookie_file(), legacy)

        yt_auth.save_cookies(NETSCAPE_SAMPLE)
        self.assertEqual(engine._resolve_cookie_file(), config.YT_AUTH_COOKIE_FILE)
        opts = engine._apply_youtube_auth({"quiet": True}, proxy="")
        self.assertEqual(opts.get("cookiefile"), config.YT_AUTH_COOKIE_FILE)

    def test_no_cookies_means_no_cookiefile(self):
        opts = engine._apply_youtube_auth({"quiet": True}, proxy="")
        self.assertNotIn("cookiefile", opts)

    def test_session_uses_private_copy_and_merges_refresh(self):
        yt_auth.save_cookies(NETSCAPE_SAMPLE)
        master = config.YT_AUTH_COOKIE_FILE
        opts = {"quiet": True, "cookiefile": master}

        class FakeYDL:
            def __init__(self, o):
                self.o = o
            def __enter__(self):
                self.temp_path = self.o["cookiefile"]
                self.assert_not_master = self.temp_path != master
                # Simulate yt-dlp rotating a cookie in its temp jar.
                with open(self.temp_path, "a", encoding="utf-8") as f:
                    f.write(".youtube.com\tTRUE\t/\tTRUE\t{0}\t__Secure-1PSID\tROTATED\n".format(FUTURE + 5))
                return self
            def __exit__(self, *a):
                return False

        created = {}

        def fake_ytdl(o):
            created["temp"] = o["cookiefile"]
            return FakeYDL(o)

        with mock.patch.object(engine.yt_dlp, "YoutubeDL", side_effect=fake_ytdl):
            with engine._ytdl_session(opts) as ydl:
                self.assertTrue(ydl.assert_not_master)

        self.assertNotEqual(created["temp"], master)
        self.assertFalse(os.path.exists(created["temp"]))  # temp copy cleaned up
        # Caller's opts is restored to the master jar so it can be reused.
        self.assertEqual(opts.get("cookiefile"), master)
        # A second session on the same opts still gets a fresh temp copy.
        second = {}
        def fake_ytdl2(o):
            second["temp"] = o["cookiefile"]
            return FakeYDL(o)
        with mock.patch.object(engine.yt_dlp, "YoutubeDL", side_effect=fake_ytdl2):
            with engine._ytdl_session(opts) as ydl:
                self.assertTrue(ydl.assert_not_master)
        self.assertNotEqual(second["temp"], master)
        self.assertFalse(os.path.exists(second["temp"]))
        self.assertEqual(opts.get("cookiefile"), master)

        cookies = yt_auth.read_cookies()
        psid = next(c for c in cookies if c["name"] == "__Secure-1PSID")
        self.assertEqual(psid["value"], "ROTATED")
        # Unrelated cookies from the master jar are preserved.
        names = {c["name"] for c in cookies}
        self.assertIn("LOGIN_INFO", names)
        self.assertIn("PREF", names)
        # Rotated-cookie write-back must never relax the private mode.
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(master).st_mode), 0o600)

    def test_friendly_error_for_unavailable_video_variants(self):
        err = Exception("ERROR: [youtube] X: This video is unavailable")
        self.assertEqual(engine._friendly_error(err), "Video unavailable — it may be private or deleted.")


class AdminPanelTests(_TempCookieMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.client = app_module.app.test_client()
        config.ADMIN_PASSWORD = "test-admin-pw"
        config.SITE_PASSWORD = ""

    def _login(self, password="test-admin-pw"):
        return self.client.post("/api/admin/login", json={"password": password})

    # ── Locked / unauthenticated ────────────────────────────────────────
    def test_locked_when_no_password_configured(self):
        config.ADMIN_PASSWORD = ""
        r = self.client.get("/admin")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Admin panel is locked", r.data)
        self.assertEqual(self._login().status_code, 403)
        self.assertEqual(self.client.get("/api/admin/youtube").status_code, 403)
        self.assertEqual(self.client.post("/api/admin/youtube/cookies", json={"cookies": NETSCAPE_SAMPLE}).status_code, 403)

    def test_requires_login_for_panel_and_api(self):
        r = self.client.get("/admin")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Admin login", r.data)
        self.assertNotIn(b"Connect the alt account", r.data)
        self.assertEqual(self.client.get("/api/admin/youtube").status_code, 401)
        r = self.client.post("/api/admin/youtube/cookies", json={"cookies": NETSCAPE_SAMPLE})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.client.post("/api/admin/youtube/verify").status_code, 401)
        self.assertEqual(self.client.post("/api/admin/youtube/disconnect").status_code, 401)
        self.assertFalse(os.path.exists(config.YT_AUTH_COOKIE_FILE))

    def test_wrong_password_and_rate_limit(self):
        self.assertEqual(self._login("wrong").status_code, 401)
        for _ in range(app_module._ADMIN_MAX_FAILS - 1):
            self._login("wrong")
        self.assertEqual(self._login("test-admin-pw").status_code, 429)
        # Different IP is unaffected.
        other = app_module.app.test_client()
        r = other.post("/api/admin/login", json={"password": "test-admin-pw"},
                       environ_overrides={"REMOTE_ADDR": "10.0.0.9"})
        self.assertEqual(r.status_code, 200)

    # ── Authenticated flows ─────────────────────────────────────────────
    def test_login_unlocks_panel_and_logout_relocks(self):
        r = self._login()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["success"], True)
        r = self.client.get("/admin")
        self.assertIn(b"Connect the alt account", r.data)
        self.assertNotIn(b"Admin login", r.data)
        self.assertEqual(self.client.get("/api/admin/youtube").status_code, 200)

        self.assertEqual(self.client.post("/api/admin/logout").status_code, 200)
        self.assertEqual(self.client.get("/api/admin/youtube").status_code, 401)

    def test_save_cookies_verify_disconnect_flow(self):
        self._login()
        # Invalid input is rejected and nothing is stored.
        r = self.client.post("/api/admin/youtube/cookies", json={"cookies": "garbage"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("error", r.get_json())
        self.assertFalse(os.path.exists(config.YT_AUTH_COOKIE_FILE))

        # Save valid cookies.
        r = self.client.post("/api/admin/youtube/cookies",
                             json={"cookies": NETSCAPE_SAMPLE, "label": "alt-yt"})
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertTrue(data["connected"])
        self.assertTrue(data["signed_in_cookies"])
        self.assertEqual(data["account_label"], "alt-yt")
        self.assertEqual(data["cookie_count"], 4)
        self.assertNotIn("SECRET-PSID-VALUE", json.dumps(data))
        self.assertTrue(os.path.isfile(config.YT_AUTH_COOKIE_FILE))

        # Engine picks up the stored jar immediately (no restart).
        self.assertEqual(engine._resolve_cookie_file(), config.YT_AUTH_COOKIE_FILE)

        # Public status endpoint works without admin auth and leaks nothing.
        pub = self.client.get("/api/youtube-status")
        self.assertEqual(pub.status_code, 200)
        pub_data = pub.get_json()
        self.assertTrue(pub_data["connected"])
        self.assertTrue(pub_data["signed_in"])
        self.assertNotIn("SECRET-PSID-VALUE", pub.text)
        self.assertNotIn("events", pub_data)

        # Health reports connection status.
        health = self.client.get("/api/health").get_json()
        self.assertTrue(health["youtube_connected"])

        # Verify calls the engine probe and records its result.
        def fake_verify():
            result = {"ok": True, "message": "YouTube accepted the request.", "video_title": "Test"}
            yt_auth.record_verification(result)
            return result

        with mock.patch.object(engine, "verify_youtube_auth", side_effect=fake_verify) as m:
            r = self.client.post("/api/admin/youtube/verify")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])
        m.assert_called_once()
        st = self.client.get("/api/admin/youtube").get_json()
        self.assertEqual(st["last_verification"]["ok"], True)
        self.assertTrue(any(e["kind"] == "verified" for e in st["events"]))

        # Disconnect deletes the jar and status reflects it.
        r = self.client.post("/api/admin/youtube/disconnect")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["connected"])
        self.assertFalse(os.path.exists(config.YT_AUTH_COOKIE_FILE))
        self.assertFalse(self.client.get("/api/health").get_json()["youtube_connected"])
        # Verify without a connection is a 400.
        self.assertEqual(self.client.post("/api/admin/youtube/verify").status_code, 400)

    def test_oversized_cookie_payload_rejected(self):
        self._login()
        big = ".youtube.com\tTRUE\t/\tTRUE\t0\tPREF\t" + ("a" * (yt_auth.MAX_RAW_BYTES + 50))
        r = self.client.post("/api/admin/youtube/cookies", json={"cookies": big})
        self.assertEqual(r.status_code, 413)

    def test_home_links_to_admin_panel(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b'href="/admin"', r.data)
        self.assertIn(b"admin.js", self.client.get("/admin").data)

    def test_site_password_does_not_block_admin_routes(self):
        config.SITE_PASSWORD = "site-pw"
        self.assertEqual(self.client.get("/api/status").status_code, 401)
        # Admin panel and its API stay reachable (protected by admin login).
        r = self.client.get("/admin")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/api/youtube-status").status_code, 200)
        self.assertEqual(self._login().status_code, 200)
        self.assertEqual(self.client.get("/api/admin/youtube").status_code, 200)


if __name__ == "__main__":
    unittest.main()
