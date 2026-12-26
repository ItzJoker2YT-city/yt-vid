"""
Application configuration module.
Centralizes all configurable settings for the YT-MP3 downloader.
Supports environment variable overrides for VPS deployment.
"""
import os

# ─── Base directory ──────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ─── Download directory ──────────────────────────────────────────────────────
DEFAULT_DOWNLOAD_DIR = os.environ.get(
    "DOWNLOAD_DIR", os.path.join(os.path.expanduser("~"), "Music", "YT-Downloads")
)

# ─── Auto-delete leftover downloads ─────────────────────────────────────────
# Files are deleted as soon as the user saves them. Anything not collected
# (or cancelled/failed partials) is deleted after this many minutes.
FILE_TTL_MINUTES = int(os.environ.get("FILE_TTL_MINUTES", "30"))
# On by default in Docker/Render (public server). Off for local runs so it
# never wipes your personal ~/Music/YT-Downloads folder.
AUTO_DELETE_DOWNLOADS = os.environ.get("AUTO_DELETE_DOWNLOADS", "").lower() in ("true", "1", "yes")

# ─── Public-server protection ───────────────────────────────────────────────
MAX_ACTIVE_PER_USER = int(os.environ.get("MAX_ACTIVE_PER_USER", "3"))   # running at once
DOWNLOADS_PER_HOUR = int(os.environ.get("DOWNLOADS_PER_HOUR", "30"))    # per visitor
SEARCHES_PER_10_MIN = int(os.environ.get("SEARCHES_PER_10_MIN", "40"))  # per visitor
# Optional: set SITE_PASSWORD to require a password (any username) for the site.
SITE_PASSWORD = os.environ.get("SITE_PASSWORD", "")
# Extra endpoints that stay reachable without the site password.
# (/admin and /api/admin/* have their own ADMIN_PASSWORD login; /api/v1 is the
# public API authenticated by API keys; /api/_internal/* is loopback-only and
# requires the API_INTERNAL_TOKEN header.)
SITE_OPEN_PATHS = ("/api/settings", "/api/health", "/static/", "/manifest.webmanifest", "/sw.js",
                   "/api/youtube-status", "/admin", "/api/admin/", "/api/v1", "/api/_internal/")
# Admin panel password (protects /admin, where the shared YouTube account is
# connected). Falls back to SITE_PASSWORD when unset; if neither is set the
# admin panel stays locked. NEVER ship a default password.
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "") or SITE_PASSWORD
# Session cookies: set SESSION_COOKIE_SECURE=1 when served over HTTPS only.
SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "").lower() in ("true", "1", "yes")
APP_SECRET_KEY = os.environ.get("APP_SECRET_KEY", "")

# ─── Database file for download history ──────────────────────────────────────
HISTORY_DB = os.path.join(BASE_DIR, "data", "history.json")  # legacy / local fallback only

# ─── Neon Postgres database ──────────────────────────────────────────────────
# Set DATABASE_URL to your Neon connection string (Dashboard → Connect).
# Leave empty to use local SQLite/JSON files instead.
DATABASE_URL = os.environ.get("DATABASE_URL", "")

# ─── Supported audio quality options (kbps) ──────────────────────────────────
QUALITY_OPTIONS = {
    "128": "128",
    "192": "192",
    "320": "320",
}

# ─── Default audio quality ───────────────────────────────────────────────────
DEFAULT_QUALITY = os.environ.get("DEFAULT_QUALITY", "320")

# ─── Flask server settings ───────────────────────────────────────────────────
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "5000"))
DEBUG = os.environ.get("DEBUG", "False").lower() in ("true", "1", "yes")

# ─── yt-dlp base options ─────────────────────────────────────────────────────
YTDLP_BASE_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "extract_flat": False,
    "socket_timeout": 15,
    "nocheckcertificate": True,
    "ignoreerrors": True,
    "no_color": True,
    "geo_bypass": True,
    "retries": 2,          # fail fast so proxy failover kicks in quickly
    "fragment_retries": 1,
}

# ─── YouTube authentication (cookies) ────────────────────────────────────────
# YouTube bot-checks datacenter IPs, so downloads may return
# "Sign in to confirm you're not a bot". Drop a Netscape-format cookies.txt
# (exported from a logged-in browser; a throwaway account is recommended) at
# YTDLP_COOKIES_FILE to unlock downloads. Absent = anonymous downloads.
YTDLP_COOKIES_FILE = os.environ.get(
    "YTDLP_COOKIES_FILE",
    os.path.join(BASE_DIR, "cookies.txt"),
)

# ─── YouTube account connection (Admin panel → shared alt account) ──────────
# The password-protected /admin page stores cookies exported from one signed-in
# YouTube (alt) account here. When present, this jar takes priority over
# cookies.txt and is used for every YouTube download / search / probe for all
# visitors. Keep it private: gitignored and chmod 600.
YT_AUTH_COOKIE_FILE = os.environ.get(
    "YT_AUTH_COOKIE_FILE",
    os.path.join(BASE_DIR, "data", "yt_cookies.txt"),
)
YT_AUTH_STATE_FILE = os.environ.get(
    "YT_AUTH_STATE_FILE",
    os.path.join(BASE_DIR, "data", "yt_auth_state.json"),
)

# ─── JavaScript runtime for PO-token providers ──────────────────────────────
# Enables bgutil/yt-dlp-ejs POT providers (e.g. /opt/deno/bin/deno). Set to ""
# to disable. Only used when the binary exists.
YTDLP_JS_RUNTIME = os.environ.get("YTDLP_JS_RUNTIME", "/opt/deno/bin/deno")

# ─── Outbound proxy rotation for YouTube downloads ────────────────────────
# THE permanent fix for the datacenter-IP bot block: route YouTube traffic
# through clean/residential IPs. Comma-separated list of proxies — the engine
# round-robins across them and fails over to the next one if a proxy is
# bot-flagged or unreachable. Format: http://user:pass@host:port,
# socks5://host:port, socks4://host:port. Leave "" to connect directly.
YTDLP_PROXY = os.environ.get("YTDLP_PROXY", "")

# ─── Maximum concurrent downloads ────────────────────────────────────────────
MAX_CONCURRENT_DOWNLOADS = max(1, int(os.environ.get("MAX_CONCURRENT", "3")))
MAX_QUEUE_SIZE = max(1, int(os.environ.get("MAX_QUEUE_SIZE", "60")))
MAX_TASKS_PER_REQUEST = 50

# ─── Halmblog reverse-engineered client (reverse-api-engineer) ───────────────
# Session env with HALMBLOG_USER_AGENT + optional Cloudflare clearance cookies.
HALMBLOG_ENV_FILE = os.environ.get(
    "HALMBLOG_ENV_FILE", os.path.join(BASE_DIR, "data", "halmblog_session.env")
)

# ─── Admin panel data (runtime files, all gitignored + chmod 600) ───────────
_DEFAULT_DATA = os.path.join(BASE_DIR, "data")
SITE_SETTINGS_FILE = os.environ.get("SITE_SETTINGS_FILE", os.path.join(_DEFAULT_DATA, "site_settings.json"))
ADMIN_AUTH_FILE = os.environ.get("ADMIN_AUTH_FILE", os.path.join(_DEFAULT_DATA, "admin_auth.json"))
ADMIN_ACTIVITY_FILE = os.environ.get("ADMIN_ACTIVITY_FILE", os.path.join(_DEFAULT_DATA, "admin_activity.json"))
API_KEYS_FILE = os.environ.get("API_KEYS_FILE", os.path.join(_DEFAULT_DATA, "api_keys.json"))
API_USAGE_FILE = os.environ.get("API_USAGE_FILE", os.path.join(_DEFAULT_DATA, "api_usage.json"))

# ─── Public API (Rust service `ytvid-api`, proxied at /api/v1) ───────────────
# The Rust service listens on loopback and forwards authenticated API calls to
# the private Flask endpoints under /api/_internal/v1 using API_INTERNAL_TOKEN.
# Keep API_INTERNAL_TOKEN, the Rust service and Flask in sync (env var).
PUBLIC_API_UPSTREAM = os.environ.get("PUBLIC_API_UPSTREAM", "http://127.0.0.1:8090").rstrip("/")
API_INTERNAL_TOKEN = os.environ.get("API_INTERNAL_TOKEN", "")

# ─── App metadata / secrets ──────────────────────────────────────────────────
VERSION = "2.2.0"
DISABLE_BACKGROUND_JOBS = os.environ.get("DISABLE_BACKGROUND_JOBS", "").lower() in ("true", "1", "yes")

# ─── Logging configuration ───────────────────────────────────────────────────
LOG_FILE = os.path.join(BASE_DIR, "data", "app.log")
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")

# ─── Reverse proxy support (Nginx / Cloudflare / Caddy) ──────────────────────
ENABLE_PROXY_FIX = os.environ.get("PROXY_FIX", "").lower() in ("true", "1", "yes")
