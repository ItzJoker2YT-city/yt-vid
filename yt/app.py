"""
Flask web application — routes and API endpoints for the YT-MP3 downloader.
"""
import os
import json
import re
import gzip
import time
import atexit
import logging
import zipfile
import ipaddress
import tempfile
import mimetypes
import threading
from urllib.parse import quote as _url_quote
from urllib.parse import urlsplit
from logging.handlers import RotatingFileHandler

import hashlib
import hmac
from datetime import timedelta
from collections import defaultdict, deque

from flask import (
    Flask, render_template, request, jsonify, send_file, send_from_directory,
    Response, g, session,
)
from werkzeug.exceptions import RequestEntityTooLarge

import config
import engine
import yt_auth
import admin_auth
import admin_log
import api_keys
import site_settings
from halmblog import (
    get_ghana_songs_cached, search_cached_songs, get_cached_songs,
    get_total_pages, get_total_songs,
    start_background_updater, build_cache, fill_missing_mp3s, resume_deep_cache,
)

# ─── App Setup ────────────────────────────────────────────────────────────────

app = Flask(__name__, static_folder="static", template_folder="templates")
app.secret_key = config.APP_SECRET_KEY or os.urandom(24)
app.config["MAX_CONTENT_LENGTH"] = 1 * 1024 * 1024  # 1 MB JSON bodies
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(getattr(config, "SESSION_COOKIE_SECURE", False)),
    SESSION_COOKIE_NAME="ytstudio_admin",
    PERMANENT_SESSION_LIFETIME=timedelta(days=14),
)
_START_TIME = time.time()

# ─── Speed: gzip/brotli for pages + JSON, long cache for static files ───────
try:
    from flask_compress import Compress
    app.config["COMPRESS_MIMETYPES"] = [
        "text/html", "text/css", "application/javascript", "text/javascript",
        "application/json", "image/svg+xml",
    ]
    Compress(app)
except ImportError:  # optional dependency
    pass
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 60 * 60 * 24 * 30  # 30 days (URLs are versioned)


def _asset_version():
    """Changes whenever app.js or style.css changes, so browsers re-download."""
    h = hashlib.sha1()
    for rel in ("static/js/app.js", "static/css/style.css",
                "static/js/admin.js", "static/css/admin.css"):
        try:
            with open(os.path.join(config.BASE_DIR, rel), "rb") as f:
                h.update(f.read())
        except OSError:
            pass
    return h.hexdigest()[:10]


ASSET_VERSION = _asset_version()


def _apply_site_defaults():
    """Apply persisted customization defaults (default quality) to runtime config."""
    try:
        s = site_settings.get()
        q = str(s.get("default_quality") or "")
        if q in config.QUALITY_OPTIONS:
            config.DEFAULT_QUALITY = q
    except Exception:
        pass


_apply_site_defaults()


# ─── Visitor identity (each IP gets its own queue + history) ────────────────
# The IP is hashed with a server secret, so the database never stores raw IPs.
_CLIENT_SALT = (os.environ.get("CLIENT_ID_SECRET") or config.DATABASE_URL or "yt-mp3").encode()


def _client_ip():
    # Render sits behind Cloudflare, which sets these and overwrites any
    # value a visitor tries to fake.
    for header in ("CF-Connecting-IP", "True-Client-IP"):
        value = request.headers.get(header, "").strip()
        if value:
            return value
    return request.remote_addr or "unknown"


def _client_id(ip):
    return hmac.new(_CLIENT_SALT, ip.encode(), hashlib.sha256).hexdigest()[:24]


# ─── Optional site password (set SITE_PASSWORD to turn on) ──────────────────
_OPEN_PATHS = tuple(getattr(config, "SITE_OPEN_PATHS", ("/api/settings", "/static/")))


@app.before_request
def _identify_visitor():
    if config.SITE_PASSWORD and not request.path.startswith(_OPEN_PATHS):
        auth = request.authorization
        if not auth or not hmac.compare_digest(auth.password or "", config.SITE_PASSWORD):
            return Response("Password required", 401,
                            {"WWW-Authenticate": 'Basic realm="YT-MP3"'})
    g.client_id = _client_id(_client_ip())
    engine.current_client.set(g.client_id)


@app.after_request
def _harden_response(response):
    """Security headers + gzip fallback (Flask-Compress covers normal cases)."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.path == "/admin" or request.path.startswith("/api/admin/"):
        response.headers["Cache-Control"] = "no-store"
    try:
        if (response.status_code == 200
                and not response.direct_passthrough
                and not response.is_streamed
                and "Content-Encoding" not in response.headers
                and "gzip" in (request.headers.get("Accept-Encoding") or "").lower()):
            ctype = response.content_type or ""
            if any(t in ctype for t in ("text/", "application/json", "application/javascript",
                                        "application/manifest+json", "image/svg")):
                data = response.get_data()
                if len(data) > 500:
                    response.set_data(gzip.compress(data, compresslevel=6))
                    response.headers["Content-Encoding"] = "gzip"
                    response.headers["Vary"] = "Accept-Encoding"
                    response.headers["Content-Length"] = str(len(response.get_data()))
    except Exception:
        pass
    return response


@app.errorhandler(400)
@app.errorhandler(404)
@app.errorhandler(405)
@app.errorhandler(413)
@app.errorhandler(429)
def _json_http_error(e):
    code = getattr(e, "code", 500)
    messages = {
        400: "Bad request", 404: "Not found", 405: "Method not allowed",
        413: "Request too large", 429: "Too many requests",
    }
    return jsonify({"error": messages.get(code, "Request failed")}), code


@app.errorhandler(RequestEntityTooLarge)
def _too_large(e):
    return jsonify({"error": "Request too large (max 1 MB)."}), 413


@app.errorhandler(500)
def _internal_error(e):
    app.logger.exception("Unhandled server error")
    return jsonify({"error": "Internal server error"}), 500


# ─── Validation helpers ───────────────────────────────────────────────────────
def _parse_url(raw):
    try:
        parsed = urlsplit((raw or "").strip())
    except (TypeError, ValueError):
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    return parsed


def _is_public_http_url(raw) -> bool:
    """Allow http/https URLs but block localhost/private IPs (SSRF guard)."""
    if not isinstance(raw, str):
        return False
    raw = raw.strip()
    parsed = _parse_url(raw)
    if not parsed or len(raw) > 2048 or parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    if host == "localhost" or host.endswith(".local") or host.endswith(".internal"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return False
    except ValueError:
        pass
    return True


def _clean_text(value, max_len=200) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:max_len]


def _clamp_arg(name, lo, hi, default):
    try:
        return max(lo, min(hi, int(request.args.get(name, default))))
    except (TypeError, ValueError):
        return default


atexit.register(engine.shutdown)


# ─── Rate limiting (per visitor, in memory) ─────────────────────────────────
_rate_hits = defaultdict(deque)
_rate_lock = threading.Lock()


def _rate_limited(kind, limit, window_seconds):
    """Return True if this visitor went over `limit` actions in the window."""
    now = time.time()
    key = (kind, g.client_id)
    with _rate_lock:
        hits = _rate_hits[key]
        while hits and now - hits[0] > window_seconds:
            hits.popleft()
        if len(hits) >= limit:
            return True
        hits.append(now)
        if len(_rate_hits) > 10000:  # don't let the table grow forever
            for k in [k for k, v in _rate_hits.items() if not v][:5000]:
                _rate_hits.pop(k, None)
    return False


def _maintenance_guard():
    """When maintenance mode is on, pause new searches / downloads (503)."""
    try:
        s = site_settings.get()
    except Exception:
        return None
    if not s.get("maintenance_enabled"):
        return None
    msg = s.get("maintenance_text") or "Downloads are paused for maintenance."
    return jsonify({"error": msg, "maintenance": True,
                    "title": s.get("maintenance_title") or "Maintenance"}), 503


def _download_guard():
    """Block a new download if maintenance mode is on or this visitor is over the limits."""
    paused = _maintenance_guard()
    if paused:
        return paused
    active = [t for t in engine.get_client_tasks(g.client_id)
              if t.status in ("queued", "downloading", "converting", "paused")]
    if len(active) >= config.MAX_ACTIVE_PER_USER:
        return jsonify({"error": f"You already have {len(active)} downloads running. "
                                 "Wait for them to finish, then try again."}), 429
    if _rate_limited("download", config.DOWNLOADS_PER_HOUR, 3600):
        return jsonify({"error": f"Download limit reached ({config.DOWNLOADS_PER_HOUR} per hour). "
                                 "Please try again later."}), 429
    return None


def _search_guard():
    paused = _maintenance_guard()
    if paused:
        return paused
    if _rate_limited("search", config.SEARCHES_PER_10_MIN, 600):
        return jsonify({"error": "Too many searches. Please wait a few minutes."}), 429
    return None


def _my_task(task_id):
    """Return the task only if it belongs to the current visitor."""
    task = engine.get_task(task_id)
    if task and task.client_id == g.client_id:
        return task
    return None


# Ensure data directory exists
os.makedirs(os.path.dirname(config.LOG_FILE), exist_ok=True)
os.makedirs(config.DEFAULT_DOWNLOAD_DIR, exist_ok=True)

# Logging — attach the rotating file handler to every app logger
handler = RotatingFileHandler(config.LOG_FILE, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
handler.setLevel(getattr(logging, config.LOG_LEVEL))
formatter = logging.Formatter("[%(asctime)s] %(levelname)s in %(name)s: %(message)s")
handler.setFormatter(formatter)
root_logger = logging.getLogger()
root_logger.setLevel(getattr(logging, config.LOG_LEVEL))
for logger_name in ("", "engine", "halmblog", "halmblog_client", "cache_db", "app"):
    lg = logging.getLogger(logger_name) if logger_name else root_logger
    if handler not in lg.handlers:
        lg.addHandler(handler)
logging.getLogger("halmblog").setLevel(logging.INFO)
stream_handler = logging.StreamHandler()
stream_handler.setFormatter(formatter)
if stream_handler not in root_logger.handlers and not any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler)
        for h in root_logger.handlers):
    root_logger.addHandler(stream_handler)

# ─── Download cleanup (public server: never keep files around) ──────────────
# Files are deleted right after the user saves them (see stream_and_delete).
# This janitor also removes anything left behind — files nobody collected,
# cancelled/failed partials, temp ZIPs, empty playlist folders — once they
# have not been touched for FILE_TTL_MINUTES. The folder is wiped on startup.

def _purge_downloads(max_age_seconds):
    import shutil
    now = time.time()
    root = config.DEFAULT_DOWNLOAD_DIR
    removed = 0
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames:
            full = os.path.join(dirpath, name)
            try:
                if now - os.path.getmtime(full) >= max_age_seconds:
                    os.remove(full)
                    removed += 1
            except OSError:
                pass
        if dirpath != root:
            try:
                if not os.listdir(dirpath):
                    os.rmdir(dirpath)
            except OSError:
                pass
    # Stray temp ZIPs from /api/download-all and playlists
    tmp = tempfile.gettempdir()
    try:
        for name in os.listdir(tmp):
            full = os.path.join(tmp, name)
            if name.startswith("ytmp3_") and name.endswith(".zip") and os.path.isfile(full) and now - os.path.getmtime(full) >= max_age_seconds:
                os.remove(full)
                removed += 1
    except OSError:
        pass
    # Tell the UI that expired files are gone, and forget old finished tasks
    for task in list(engine.active_downloads.values()):
        if getattr(task, "filepath", "") and not os.path.exists(task.filepath):
            task.filepath = ""
        if task.status in ("done", "error") and not task.filepath and max_age_seconds:
            try:
                age = now - time.mktime(time.strptime(task.created_at[:19], "%Y-%m-%dT%H:%M:%S"))
            except (TypeError, ValueError):
                age = 0
            if age >= max_age_seconds * 2:
                engine.active_downloads.pop(task.id, None)
    if removed:
        app.logger.info(f"Cleanup: deleted {removed} leftover file(s)")


def _start_janitor():
    _purge_downloads(0)  # fresh start: nothing from a previous run survives
    while True:
        time.sleep(300)
        try:
            _purge_downloads(config.FILE_TTL_MINUTES * 60)
        except Exception as e:  # noqa: BLE001
            app.logger.error(f"Cleanup failed: {e}")


if config.AUTO_DELETE_DOWNLOADS:
    threading.Thread(target=_start_janitor, daemon=True, name="download-janitor").start()

# ─── Cache Pre-warming ────────────────────────────────────────────────────────
# Pre-warm search cache for top trending artists in the background so the
# first user click hits the cache instead of waiting for yt-dlp.
_TRENDING_QUERIES = [
    f"{artist} 2026 latest song"
    for artist in [
        "Black Sherif", "Sarkodie", "Stonebwoy", "KiDi", "King Promise",
        "Shatta Wale", "Kuami Eugene", "Gyakie", "Medikal", "Kelvyn Boy",
    ]
]

def _start_prewarm():
    import time
    time.sleep(3)   # let the server finish starting before hitting the network
    engine.prewarm_cache(_TRENDING_QUERIES)

if not config.DISABLE_BACKGROUND_JOBS:
    threading.Thread(target=_start_prewarm, daemon=True, name="cache-prewarm").start()

# ─── Ghana Music Auto-Update ──────────────────────────────────────────────────
def _start_ghana_cache():
    import time
    try:
        # Load the saved song list from the database right away, so the site
        # has songs to show before any scraping happens.
        import cache_db
        app.logger.info("Song list ready: %d songs", cache_db.warm_cache())
    except Exception as e:
        app.logger.warning("Could not preload song list: %s", e)
    time.sleep(2)
    try:
        # Fast build: listing only (1-2 HTTP requests)
        build_cache(max_pages=3)
    except Exception as e:
        app.logger.warning("Initial Ghana music cache build failed: %s", e)

    # 1. Page-1 rapid updater: checks every 60s for NEWLY posted songs on page 1
    def _rapid_updater():
        from halmblog import check_for_updates
        backoff = 60.0   # start at 60s
        max_backoff = 600.0
        last_run_new = True
        while True:
            try:
                time.sleep(backoff)
                added = check_for_updates()  # checks page 1 only — finds new posts
                if added > 0:
                    last_run_new = True
                    backoff = max(30.0, backoff * 0.5)   # got new songs → check faster!
                    app.logger.info("Rapid updater: +%d NEW listings (next check in %.0fs)", added, backoff)
                else:
                    if last_run_new:
                        backoff = 60.0
                    else:
                        backoff = min(max_backoff, backoff * 1.15)  # nothing new → back off
                    last_run_new = False
            except Exception as e:
                app.logger.debug("Rapid updater error: %s", e)
                time.sleep(120)
    threading.Thread(target=_rapid_updater, daemon=True, name="ghana-rapid-updater").start()

    # 2. Old periodic updater (30-min) keeps checking in case we miss anything
    start_background_updater()

    # 3. Background MP3 filler (fills missing MP3s over time)
    def _mp3_filler():
        from halmblog import mp3_filler_blocked
        while True:
            try:
                time.sleep(120)   # every 2 minutes, fill 15 missing MP3s
                fill_missing_mp3s(limit=15)
                if mp3_filler_blocked():
                    # WAF/IP block on song pages — stop hammering, let it cool down.
                    app.logger.warning("Halmblog song pages blocked from this IP — MP3 filler paused for 1 hour")
                    time.sleep(3600)
                else:
                    time.sleep(1800)  # then every 30 minutes
            except Exception as e:
                app.logger.debug("MP3 filler error: %s", e)
    threading.Thread(target=_mp3_filler, daemon=True, name="ghana-mp3-filler").start()

    # 4. Deep cache builder: constantly crawling new pages in background
    def _deep_auto_crawler():
        while True:
            try:
                time.sleep(300)   # every 5 minutes, try to extend cache
                resume_deep_cache(max_pages=100)
                time.sleep(1800)  # then rest 30 min
            except Exception as e:
                app.logger.debug("Deep crawler error: %s", e)
    threading.Thread(target=_deep_auto_crawler, daemon=True, name="ghana-deep-crawler").start()

if not config.DISABLE_BACKGROUND_JOBS:
    threading.Thread(target=_start_ghana_cache, daemon=True, name="ghana-cache-build").start()
else:
    app.logger.info("Background jobs disabled (DISABLE_BACKGROUND_JOBS=1)")


# ─── Admin panel: shared YouTube account connection ──────────────────────────
_ADMIN_FAILS = defaultdict(deque)
_ADMIN_FAILS_LOCK = threading.Lock()
_ADMIN_MAX_FAILS = 8
_ADMIN_FAIL_WINDOW = 15 * 60


def _is_admin():
    if not session.get("is_admin"):
        return False
    try:
        return int(session.get("admin_epoch", -1)) == admin_auth.session_epoch()
    except (TypeError, ValueError):
        return False


def _admin_api_guard():
    """Return a JSON error response when the admin API is locked or not authed."""
    if admin_auth.panel_locked():
        return jsonify({"error": "Admin panel is locked — set ADMIN_PASSWORD on the server."}), 403
    if not _is_admin():
        return jsonify({"error": "Admin login required."}), 401
    return None


@app.route("/admin")
def admin_page():
    """Admin panel — YouTube account, customize, API keys, queue, cache, logs, security."""
    return render_template(
        "admin.html",
        admin_authed=_is_admin(),
        admin_locked=admin_auth.panel_locked(),
        asset_version=ASSET_VERSION,
        version=config.VERSION,
    )


@app.route("/api/admin/login", methods=["POST"])
def api_admin_login():
    if admin_auth.panel_locked():
        return jsonify({"error": "Admin panel is locked — set ADMIN_PASSWORD on the server."}), 403
    ip = _client_ip()
    now = time.time()
    with _ADMIN_FAILS_LOCK:
        if len(_ADMIN_FAILS) > 5000:
            for key in [k for k, v in _ADMIN_FAILS.items()
                        if not v or now - v[-1] > _ADMIN_FAIL_WINDOW][:4000]:
                _ADMIN_FAILS.pop(key, None)
        fails = _ADMIN_FAILS[ip]
        while fails and now - fails[0] > _ADMIN_FAIL_WINDOW:
            fails.popleft()
        if len(fails) >= _ADMIN_MAX_FAILS:
            return jsonify({"error": "Too many failed attempts. Try again in 15 minutes."}), 429
    data = request.get_json(silent=True) or {}
    given = str(data.get("password") or "")
    if not admin_auth.verify_password(given):
        with _ADMIN_FAILS_LOCK:
            _ADMIN_FAILS[ip].append(now)
        return jsonify({"error": "Incorrect admin password."}), 401
    with _ADMIN_FAILS_LOCK:
        _ADMIN_FAILS.pop(ip, None)
    session.clear()
    session["is_admin"] = True
    session["admin_epoch"] = admin_auth.session_epoch()
    session.permanent = True
    app.logger.info("Admin login succeeded from %s", ip)
    admin_log.log("login", f"Admin signed in from {ip}")
    return jsonify({"success": True})


@app.route("/api/admin/logout", methods=["POST"])
def api_admin_logout():
    if _is_admin():
        admin_log.log("logout", "Admin signed out")
    session.clear()
    return jsonify({"success": True})


@app.route("/api/admin/youtube", methods=["GET"])
def api_admin_youtube_status():
    blocked = _admin_api_guard()
    if blocked:
        return blocked
    return jsonify(yt_auth.status())


@app.route("/api/admin/youtube/cookies", methods=["POST"])
def api_admin_youtube_save():
    """Store cookies exported from a signed-in YouTube session (paste or upload)."""
    blocked = _admin_api_guard()
    if blocked:
        return blocked
    data = request.get_json(silent=True) or {}
    raw = data.get("cookies")
    label = _clean_text(data.get("label", ""), 60) if isinstance(data, dict) else ""
    source = "paste"
    if not isinstance(raw, str) or not raw.strip():
        upload = request.files.get("cookies_file")
        if upload is not None:
            raw = upload.read(yt_auth.MAX_RAW_BYTES + 1).decode("utf-8", errors="replace")
            source = "upload"
    if not isinstance(raw, str) or not raw.strip():
        return jsonify({"error": "Paste exported cookies or upload a cookies.txt / JSON export."}), 400
    if len(raw.encode("utf-8", errors="ignore")) > yt_auth.MAX_RAW_BYTES:
        return jsonify({"error": "Cookies are too large (max 512 KB). Export only youtube.com cookies."}), 413
    try:
        status = yt_auth.save_cookies(raw, label=label, source=source)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    admin_log.log("youtube", f"Connected YouTube cookies ({status.get('cookie_count', 0)} cookies, "
                             f"{'signed-in' if status.get('signed_in_cookies') else 'no sign-in cookies'})")
    return jsonify(status)


@app.route("/api/admin/youtube/verify", methods=["POST"])
def api_admin_youtube_verify():
    """Run a real yt-dlp request against YouTube with the stored cookies."""
    blocked = _admin_api_guard()
    if blocked:
        return blocked
    if not yt_auth.status().get("connected"):
        return jsonify({"ok": False, "message": "No YouTube account connected yet."}), 400
    result = engine.verify_youtube_auth()
    admin_log.log("youtube", "YouTube verification " + ("passed" if result.get("ok") else "failed"))
    return jsonify(result)


@app.route("/api/admin/youtube/disconnect", methods=["POST"])
def api_admin_youtube_disconnect():
    blocked = _admin_api_guard()
    if blocked:
        return blocked
    status = yt_auth.clear()
    status["events"] = [{"at": yt_auth.utc_now(), "kind": "disconnected",
                         "message": "Disconnected from the Admin panel"}]
    admin_log.log("youtube", "Disconnected the YouTube account (cookie jar deleted)")
    return jsonify(status)


@app.route("/api/youtube-status")
def api_youtube_status():
    """Public, non-sensitive status: is a shared YouTube account connected?"""
    return jsonify(yt_auth.public_status())


# Extra admin sections (overview, customize, API keys, queue, cache, logs, security)
from admin_routes import admin_bp  # noqa: E402

app.register_blueprint(admin_bp)


# ─── Page Routes ──────────────────────────────────────────────────────────────

@app.route("/")
def index():
    """Main page — the downloader UI."""
    return render_template("index.html", default_quality=config.DEFAULT_QUALITY,
                           site=site_settings.get(),
                           asset_version=ASSET_VERSION, version=config.VERSION)


@app.route("/sw.js")
def service_worker():
    resp = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/manifest.webmanifest")
def manifest():
    return send_from_directory(app.static_folder, "manifest.webmanifest",
                               mimetype="application/manifest+json")


@app.route("/api/health")
def api_health():
    """Public health/status endpoint (no auth) for monitoring."""
    import shutil as _shutil
    cache_age = None
    try:
        cache_age = round(time.time() - os.path.getmtime(config.LOG_FILE), 1)
    except OSError:
        pass
    try:
        disk_free = _shutil.disk_usage(config.DEFAULT_DOWNLOAD_DIR).free
    except OSError:
        disk_free = None
    return jsonify({
        "status": "ok",
        "version": config.VERSION,
        "uptime_seconds": round(time.time() - _START_TIME, 1),
        "queue_size": engine.queue_size(),
        "cache_songs": get_total_songs(),
        "cache_age_seconds": cache_age,
        "disk_free_bytes": disk_free,
        "background_jobs": not config.DISABLE_BACKGROUND_JOBS,
        "youtube_connected": yt_auth.status().get("connected", False),
        "maintenance": bool(site_settings.get().get("maintenance_enabled")),
    })


# ─── API Routes ───────────────────────────────────────────────────────────────

@app.route("/api/download", methods=["POST"])
def api_download():
    """Start a download for one or more URLs. Handles single videos and playlists."""
    data = request.get_json(silent=True) or {}
    urls = data.get("urls", [])
    quality = str(data.get("quality", config.DEFAULT_QUALITY))
    # Public site: never let the browser choose where files are written.
    output_dir = config.DEFAULT_DOWNLOAD_DIR
    trim_start = data.get("trim_start", None)
    trim_end = data.get("trim_end", None)
    dl_type = data.get("dl_type", "audio")

    if not isinstance(urls, list):
        return jsonify({"error": "urls must be a list"}), 400
    cleaned = []
    for u in urls:
        if isinstance(u, str) and _is_public_http_url(u):
            cleaned.append(u.strip())
    if not cleaned:
        return jsonify({"error": "No valid URLs provided"}), 400
    cleaned = cleaned[:config.MAX_TASKS_PER_REQUEST]
    blocked = _download_guard()
    if blocked:
        return blocked
    if engine.queue_size() + len(cleaned) > config.MAX_QUEUE_SIZE:
        return jsonify({"error": "Server queue is full — try again shortly"}), 429

    if dl_type not in ["audio", "video"]:
        dl_type = "audio"

    if dl_type == "video":
        if quality not in ["1080p", "720p", "480p", "best"]:
            quality = "best"
    else:
        if quality not in config.QUALITY_OPTIONS:
            quality = config.DEFAULT_QUALITY

    if (trim_start not in (None, "") and not engine.validate_trim(trim_start)) or \
       (trim_end not in (None, "") and not engine.validate_trim(trim_end)):
        return jsonify({"error": "Invalid trim time — use mm:ss or hh:mm:ss"}), 400
    trim_start = engine.validate_trim(trim_start)
    trim_end = engine.validate_trim(trim_end)

    all_tasks = []
    for url in cleaned:
        task_list = engine.start_download(url, output_dir, quality, trim_start, trim_end, dl_type=dl_type)
        all_tasks.extend([t.to_dict() for t in task_list])

    return jsonify({"tasks": all_tasks})


@app.route("/api/playlist-info", methods=["POST"])
def api_playlist_info():
    """
    Probe a URL and return playlist metadata (title + track count)
    without starting a download. Used by the frontend to show a
    confirmation before queuing potentially hundreds of tracks.
    """
    blocked = _search_guard()
    if blocked:
        return blocked
    data = request.get_json(silent=True) or {}
    url = _clean_text(data.get("url", ""), 2048)
    if not url:
        return jsonify({"error": "No URL provided"}), 400
    if not _is_public_http_url(url):
        return jsonify({"error": "Invalid URL"}), 400

    info = engine.probe_url(url)
    if info.get("error"):
        info["error"] = "Could not retrieve info"
    return jsonify(info)


@app.route("/api/status")
def api_status():
    """Get the status of all active downloads."""
    return jsonify({"tasks": engine.get_all_tasks(g.client_id)})


@app.route("/api/task/<task_id>")
def api_task_status(task_id):
    """Get status of a single task."""
    task = _my_task(task_id)
    if task:
        return jsonify(task.to_dict())
    return jsonify({"error": "Task not found"}), 404


@app.route("/api/pause/<task_id>", methods=["POST"])
def api_pause(task_id):
    """Pause a download."""
    if _my_task(task_id) and engine.pause_task(task_id):
        return jsonify({"success": True})
    return jsonify({"error": "Cannot pause this task"}), 400


@app.route("/api/resume/<task_id>", methods=["POST"])
def api_resume(task_id):
    """Resume a paused download."""
    if _my_task(task_id) and engine.resume_task(task_id):
        return jsonify({"success": True})
    return jsonify({"error": "Cannot resume this task"}), 400


@app.route("/api/cancel/<task_id>", methods=["POST"])
def api_cancel(task_id):
    """Cancel a download."""
    if _my_task(task_id) and engine.cancel_task(task_id):
        return jsonify({"success": True})
    return jsonify({"error": "Cannot cancel this task"}), 400


@app.route("/api/remove/<task_id>", methods=["POST"])
def api_remove(task_id):
    """Remove a finished task from the list."""
    if _my_task(task_id) and engine.remove_task(task_id):
        return jsonify({"success": True})
    return jsonify({"error": "Task not found"}), 404


@app.route("/api/task/<task_id>/retry", methods=["POST"])
def api_retry(task_id):
    """Re-queue a failed/finished task with its original parameters."""
    task = _my_task(task_id)
    if not task:
        return jsonify({"error": "Task not found"}), 404
    blocked = _download_guard()
    if blocked:
        return blocked
    tasks = engine.retry_task(task_id)
    if not tasks:
        return jsonify({"error": "Task not found"}), 404
    return jsonify({"success": True, "tasks": [t.to_dict() for t in tasks]})


@app.route("/api/stream/<task_id>")
def api_stream(task_id):
    """Inline audio/video preview with HTTP Range support (no deletion)."""
    task = _my_task(task_id)
    path = None
    filename = task_id
    if task and task.filepath and os.path.isfile(task.filepath):
        path, filename = task.filepath, task.filename or task_id
    else:
        history_entry = next((i for i in engine.get_history(g.client_id)
                              if i.get("id") == task_id), None)
        if history_entry and history_entry.get("filepath") and os.path.isfile(history_entry["filepath"]):
            path, filename = history_entry["filepath"], history_entry.get("filename") or task_id
    if not path:
        return jsonify({"error": "File not found"}), 404
    return _serve_range(path, filename, disposition="inline")


@app.route("/api/search", methods=["POST"])
def api_search():
    """Search YouTube for videos."""
    blocked = _search_guard()
    if blocked:
        return blocked
    data = request.get_json(silent=True) or {}
    query = data.get("query", "").strip()
    if not query:
        return jsonify({"error": "No search query provided"}), 400

    results = engine.search_youtube(query, max_results=48)
    return jsonify({"results": results})


@app.route("/api/artist-albums", methods=["POST"])
def api_artist_albums():
    """Search YouTube for an artist's albums and playlists."""
    blocked = _search_guard()
    if blocked:
        return blocked
    data = request.get_json(silent=True) or {}
    artist = data.get("artist", "").strip()
    if not artist:
        return jsonify({"error": "No artist provided"}), 400
    albums = engine.search_artist_albums(artist)
    return jsonify({"albums": albums})


@app.route("/api/ghana-music")
def api_ghana_music():
    """Return Ghana Music songs from local cache (fast, no external APIs).
    On first call (empty cache) triggers a build; afterwards serves from JSON file.
    """
    try:
        page = _clamp_arg("page", 1, 100000, 1)
        limit = _clamp_arg("limit", 1, 100, 20)
        force = request.args.get("force", "").lower() == "true"
        songs = get_ghana_songs_cached(page=page, limit=limit, force_raw=force)
        return jsonify({"songs": songs})
    except Exception as e:
        app.logger.error("Ghana music cache failed: %s", e)
        return jsonify({"error": "Could not load Ghana music"}), 500


@app.route("/api/ghana-music/info")
def api_ghana_music_info():
    """Return total pages and total songs count for pagination."""
    try:
        return jsonify({
            "total_songs": get_total_songs(),
            "total_pages": get_total_pages(),
            "per_page": 20,
        })
    except Exception as e:
        app.logger.error("Ghana music info failed: %s", e)
        return jsonify({"error": "Could not load Ghana music info"}), 500


@app.route("/api/ghana-music/search", methods=["POST"])
def api_ghana_music_search():
    """Search the local archive without triggering a crawl for every query."""
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "").strip()[:120]
    page = max(1, request.args.get("page", 1, type=int))
    limit = min(100, max(1, request.args.get("limit", 20, type=int)))
    try:
        results = search_cached_songs(query)
        start = (page - 1) * limit
        return jsonify({
            "songs": [_ghana_song_result(s) for s in results[start:start + limit]],
            "total_results": len(results),
            "query": query,
            "page": page,
            "limit": limit,
        })
    except Exception as e:
        app.logger.error("Ghana music search failed: %s", e)
        return jsonify({"error": "Search failed"}), 500


@app.route("/api/ghana-music/search-next", methods=["POST"])
def api_ghana_music_search_next():
    """Compatibility endpoint: same cache-backed pagination as search."""
    blocked = _search_guard()
    if blocked:
        return blocked
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "").strip()[:120]
    try:
        page = max(1, int(data.get("page") or 1))
        limit = min(50, max(1, int(data.get("limit") or 20)))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid page or limit"}), 400
    results = search_cached_songs(query) if query else []
    start = (page - 1) * limit
    return jsonify({
        "songs": [_ghana_song_result(s) for s in results[start:start + limit]],
        "total_results": len(results),
        "query": query,
        "page": page,
        "limit": limit,
    })

def _ghana_song_result(song):
    """Return only public fields, matching the regular feed endpoint."""
    return {
        key: song.get(key) for key in
        ("title", "artist", "page_url", "thumbnail", "date", "mp3_url", "mp3_url_fallback")
    } | {"has_mp3": bool(song.get("mp3_url"))}


@app.route("/api/ghana-music/deep-cache", methods=["POST"])
def api_ghana_music_deep_cache():
    """Trigger deep cache build/resume in the background."""
    blocked = _search_guard()
    if blocked:
        return blocked
    data = request.get_json(silent=True) or {}
    max_pages = min(data.get("max_pages", 50), 200)
    threading.Thread(
        target=resume_deep_cache,
        args=(max_pages,),
        daemon=True,
        name="ghana-deep-cache",
    ).start()
    return jsonify({
        "success": True,
        "message": f"Deep cache building started (up to {max_pages} pages)"
    })


@app.route("/api/ghana-music/detail", methods=["POST"])
def api_ghana_music_detail():
    """Scrape a specific Halmblog song page for MP3 link."""
    data = request.get_json(silent=True) or {}
    page_url = data.get("url", "").strip()
    if not _is_ghana_url(page_url):
        return jsonify({"error": "Enter a Ghana Music source link"}), 400
    try:
        from halmblog import scrape_song_page
        detail = scrape_song_page(page_url)
        return jsonify(detail)
    except Exception as e:
        app.logger.error("Ghana music detail scrape failed: %s", e)
        return jsonify({"error": "Could not load song details"}), 500


@app.route("/api/ghana-music/download", methods=["POST"])
def api_ghana_music_download():
    """
    Start a direct MP3 download from a Halmblog.com song page.
    Body: { mp3_url, title, artist, thumbnail } — all extracted by the frontend.
    """
    data = request.get_json(silent=True) or {}
    mp3_url = data.get("mp3_url", "").strip()
    fallback_url = data.get("fallback_url", "").strip()
    title = data.get("title", "").strip()
    artist = data.get("artist", "").strip()
    thumbnail = data.get("thumbnail", "").strip()
    quality = "source"  # Direct MP3 files are saved as-is, not transcoded.
    output_dir = config.DEFAULT_DOWNLOAD_DIR

    if not _is_ghana_url(mp3_url, mp3=True):
        return jsonify({"error": "Invalid Ghana Music MP3 link"}), 400
    if fallback_url and not _is_ghana_url(fallback_url, mp3=True, archive=True):
        return jsonify({"error": "Invalid fallback MP3 link"}), 400
    if thumbnail and not _is_ghana_url(thumbnail):
        thumbnail = ""
    blocked = _download_guard()
    if blocked:
        return blocked

    try:
        tasks = engine.start_direct_download(
            mp3_url, title=title, artist=artist, thumbnail=thumbnail,
            output_dir=output_dir, quality=quality, fallback_url=fallback_url,
        )
        if tasks and len(tasks) > 0:
            return jsonify({
                "success": True,
                "task_id": tasks[0].id,
                "tasks": [t.to_dict() for t in tasks]
            })
        return jsonify({"error": "Failed to queue download"}), 500
    except Exception as e:
        app.logger.error("Ghana music direct download failed: %s", e)
        return jsonify({"error": "Failed to queue download"}), 500

def _is_ghana_url(value, mp3=False, archive=False):
    """Only accept links to the source archive, not arbitrary server URLs."""
    try:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or parsed.username or parsed.password:
            return False
        if parsed.hostname in ("www.halmblog.com", "halmblog.com"):
            return not mp3 or parsed.path.lower().endswith(".mp3")
        return bool(archive and mp3 and parsed.hostname == "web.archive.org"
                    and "halmblog.com/" in parsed.path.lower()
                    and ".mp3" in parsed.path.lower())
    except (TypeError, ValueError):
        return False


@app.route("/api/ghana-music/youtube-download", methods=["POST"])
def api_ghana_music_youtube_download():
    """Fallback downloader: when halmblog's direct MP3 can't be reached
    (WAF IP block, or the page simply has no direct link), queue the song
    from YouTube instead — reusing the app's normal yt-dlp MP3 pipeline.
    Works from any IP and needs no scraping of the blocked site."""
    data = request.get_json(silent=True) or {}
    title = data.get("title", "").strip()
    artist = data.get("artist", "").strip()
    quality = data.get("quality", config.DEFAULT_QUALITY)
    if not title and not artist:
        return jsonify({"error": "No song info provided"}), 400
    blocked = _download_guard()
    if blocked:
        return blocked

    query = f"{artist} {title} official audio" if artist else f"{title} official audio"
    try:
        results = engine.search_youtube(query, max_results=6)
    except Exception as e:
        app.logger.error("YouTube fallback search failed: %s", e)
        return jsonify({"error": "YouTube search failed"}), 500

    if not results:
        return jsonify({"error": f"Could not find '{query}' on YouTube"}), 404

    best = next(
        (r for r in results if artist and artist.lower() in (r.get("title") or "").lower()),
        results[0],
    )
    tasks = engine.start_download(best["url"], quality=quality, dl_type="audio")
    return jsonify({
        "success": True,
        "query": query,
        "youtube_title": best.get("title"),
        "tasks": [t.to_dict() for t in tasks],
    })


def _history_public(entry: dict) -> dict:
    """History entry without server paths, with availability + type hints."""
    out = {k: v for k, v in entry.items() if k != "filepath"}
    fp = entry.get("filepath")
    out["has_file"] = bool(fp and os.path.isfile(fp))
    out["dl_type"] = entry.get("dl_type") or (
        "video" if str(entry.get("quality", "")) in ("1080p", "720p", "480p", "best") else "audio")
    out["source"] = entry.get("source") or (
        "halmblog" if ("halmblog.com" in str(entry.get("url", "")) or
                       "web.archive.org" in str(entry.get("url", ""))) else "youtube")
    return out


@app.route("/api/history")
def api_history():
    """Get this visitor's download history (optionally filtered by ?q=)."""
    q = (request.args.get("q") or "").lower().strip()
    history = engine.get_history(g.client_id)
    if q:
        history = [h for h in history
                   if q in (h.get("title") or "").lower() or q in (h.get("artist") or "").lower()]
    items = [_history_public(h) for h in history]
    return jsonify({"history": items, "total": len(items)})


@app.route("/api/history-ids")
def api_history_ids():
    """Return lightweight set of video IDs + URLs already in history.
    Used by the frontend to show 'Already Downloaded' badges on search results.
    """
    history = engine.get_history(g.client_id)
    ids = set()
    urls = set()
    for item in history:
        if item.get("id"):
            ids.add(item["id"])
        if item.get("url"):
            urls.add(item["url"])
    return jsonify({"ids": list(ids), "urls": list(urls)})


@app.route("/api/history/clear", methods=["POST"])
def api_clear_history():
    """Clear download history."""
    engine.clear_history(g.client_id)
    return jsonify({"success": True})


@app.route("/api/history/delete", methods=["POST"])
def api_delete_history():
    """Delete a single history entry."""
    data = request.get_json(silent=True) or {}
    entry_id = _clean_text(data.get("id", ""), 64)
    if not entry_id:
        return jsonify({"error": "Missing id"}), 400
    if engine.delete_history_entry(entry_id, g.client_id):
        return jsonify({"success": True})
    return jsonify({"error": "Entry not found"}), 404


@app.route("/api/settings", methods=["GET", "PATCH"])
def api_settings():
    """Return current settings/defaults (GET) or update runtime default quality (PATCH)."""
    if request.method == "PATCH":
        data = request.get_json(silent=True) or {}
        q = str(data.get("default_quality", ""))
        if q in config.QUALITY_OPTIONS:
            config.DEFAULT_QUALITY = q
        else:
            return jsonify({"error": "Invalid default_quality"}), 400
    return jsonify({
        "default_quality": config.DEFAULT_QUALITY,
        "download_dir": config.DEFAULT_DOWNLOAD_DIR,
        "quality_options": list(config.QUALITY_OPTIONS.keys()),
        "max_concurrent": config.MAX_CONCURRENT_DOWNLOADS,
        "max_queue": config.MAX_QUEUE_SIZE,
        "version": config.VERSION,
        "site": site_settings.public(),
    })


# ─── Streaming helpers start ---------------------------------------------------

def _safe_disposition(filename: str) -> str:
    """Build a latin-1-safe Content-Disposition filename value.
    Waitress encodes response headers as latin-1, so a filename with non-ASCII
    characters (e.g. 'Ɛ' in Ghanaian titles) crashes the response. The ASCII
    fallback goes in plain `filename=`; the exact name rides in the RFC 5987
    `filename*=UTF-8''...` token."""
    ascii_name = filename.encode("ascii", "ignore").decode("ascii").strip() or "download"
    ascii_name = re.sub(r'[\\/"]', "_", ascii_name)
    encoded = _url_quote(filename, safe="")
    return f'filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}'


def _range_stream(path):
    """Return (start, end, size) parsed from a Range header, or None if invalid."""
    rng = request.headers.get("Range")
    size = os.path.getsize(path)
    if not rng or not rng.startswith("bytes="):
        return 0, size - 1, size
    spec = rng[len("bytes="):].split(",")[0].strip()
    m = re.match(r"^(\d*)-(\d*)$", spec)
    if not m:
        return 0, size - 1, size
    start_s, end_s = m.groups()
    if start_s == "" and end_s == "":
        return 0, size - 1, size
    if start_s == "":
        start = max(0, size - int(end_s))
        end = size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else size - 1
    if start >= size or end < start:
        return None
    return start, min(end, size - 1), size


def _file_generator(path, start, end, chunk_size=65536):
    remaining = end - start + 1
    with open(path, "rb") as f:
        f.seek(start)
        while remaining > 0:
            data = f.read(min(chunk_size, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


def _serve_range(path, download_name, disposition="inline"):
    """Serve a file with HTTP Range support (audio preview or attachment)."""
    parsed = _range_stream(path)
    if parsed is None:
        return jsonify({"error": "Requested range not satisfiable"}), 416
    start, end, size = parsed
    mime_type = mimetypes.guess_type(path)[0] or "application/octet-stream"
    headers = {
        "Content-Type": mime_type,
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1),
        "Content-Disposition": (
            f"attachment; {_safe_disposition(download_name)}" if disposition == "attachment"
            else f"inline; filename*=UTF-8''{_url_quote(download_name or 'audio', safe='')}"
        ),
    }
    status = 200
    if request.headers.get("Range"):
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return Response(_file_generator(path, start, end), status=status, headers=headers)


def stream_and_delete(file_path, original_tasks=None, task_ref=None):
    """
    Generator that streams a file in chunks and then deletes it from disk.
    If original_tasks is provided, it also deletes the source files (used for ZIPs).
    If task_ref is provided, clears task.filepath after streaming so the UI
    updates correctly (only after the file has actually been served).
    """
    chunk_size = 65536
    try:
        with open(file_path, 'rb') as f:
            while True:
                data = f.read(chunk_size)
                if not data:
                    break
                yield data
    finally:
        # Delete the streamed file (e.g. MP3/MP4 or the temp ZIP)
        try:
            os.remove(file_path)
            app.logger.info(f"Deleted file after serving: {file_path}")
        except Exception as e:
            app.logger.error(f"Failed to delete {file_path}: {e}")

        # Clear the task filepath so the UI knows the file is gone
        if task_ref is not None:
            task_ref.filepath = ""

        # If this was a ZIP stream, clean up the original downloaded files too
        if original_tasks:
            for t in original_tasks:
                if getattr(t, 'filepath', None) and os.path.exists(t.filepath):
                    try:
                        os.remove(t.filepath)
                        t.filepath = ""  # Update state so UI knows it's gone
                    except Exception as e:
                        app.logger.error(f"Failed to delete original file {t.filepath}: {e}")
            _purge_empty_dirs()

def _purge_empty_dirs():
    root = config.DEFAULT_DOWNLOAD_DIR
    for dirpath, _dirs, _files in os.walk(root, topdown=False):
        if dirpath != root:
            try:
                if not os.listdir(dirpath):
                    os.rmdir(dirpath)
            except OSError:
                pass


@app.route("/api/file-available")
def api_file_available():
    """Tell the browser whether a Save / ZIP link still has a file behind it.
    Files are deleted after saving, after FILE_TTL_MINUTES, and on restart."""
    link = request.args.get("link", "")
    m = re.match(r"^/api/download-file/([\w-]+)$", link)
    if m:
        task = _my_task(m.group(1))
        ok = bool(task and task.filepath and os.path.exists(task.filepath))
        return jsonify({"available": ok})
    m = re.match(r"^/api/download-playlist/([\w-]+)$", link)
    tasks = engine.get_client_tasks(g.client_id)
    if m:
        tasks = [t for t in tasks if t.playlist_id == m.group(1)]
    elif link != "/api/download-all":
        return jsonify({"available": False})
    ok = any(t.status == "done" and t.filepath and os.path.exists(t.filepath) for t in tasks)
    return jsonify({"available": ok})


@app.route("/api/download-file/<task_id>")
def api_download_file(task_id):
    """Serve a specific downloaded MP3/MP4 file, then delete it from the host."""
    task = _my_task(task_id)
    if not task:
        # Check history if not in active tasks
        history = engine.get_history(g.client_id)
        history_entry = next((item for item in history if item.get("id") == task_id), None)
        if history_entry and history_entry.get("filepath") and os.path.exists(history_entry["filepath"]):
            mime_type, _ = mimetypes.guess_type(history_entry["filepath"])
            return Response(stream_and_delete(history_entry["filepath"]), headers={
                "Content-Disposition": f"attachment; {_safe_disposition(history_entry['filename'])}",
                "Content-Type": mime_type or "application/octet-stream"
            })
        return jsonify({"error": "File not found"}), 404

    if not task.filepath or not os.path.exists(task.filepath):
        return jsonify({"error": "File not found on disk"}), 404

    mime_type, _ = mimetypes.guess_type(task.filepath)
    # Pass task_ref so filepath is cleared AFTER streaming completes,
    # not before — this prevents the Save button from vanishing prematurely.
    response = Response(stream_and_delete(task.filepath, task_ref=task), headers={
        "Content-Disposition": f"attachment; {_safe_disposition(task.filename)}",
        "Content-Type": mime_type or "application/octet-stream"
    })
    return response


@app.route("/api/download-playlist/<playlist_id>")
def api_download_playlist(playlist_id):
    """Generate and serve a ZIP file of all completed tracks in a playlist."""
    tasks = [t for t in engine.get_client_tasks(g.client_id) if t.playlist_id == playlist_id and t.status == "done"]

    if not tasks:
        return jsonify({"error": "No completed tracks found for this playlist"}), 404

    playlist_title = tasks[0].playlist_title or "playlist"
    return _generate_zip(tasks, playlist_title)


@app.route("/api/download-all")
def api_download_all():
    """Generate and serve a ZIP file of ALL completed tracks in the queue."""
    tasks = [t for t in engine.get_client_tasks(g.client_id) if t.status == "done"]

    if not tasks:
        return jsonify({"error": "No completed tracks found in queue"}), 404

    return _generate_zip(tasks, "all_downloads")


def _generate_zip(tasks, base_filename):
    """Helper to generate and return a ZIP response for a list of tasks."""
    safe_title = "".join(c for c in base_filename if c.isalnum() or c in (" ", "-", "_" )).strip()
    if not safe_title:
        safe_title = "downloads"

    def _playlist_scan_dir(task):
        if not getattr(task, "playlist_title", None):
            return None
        safe_pl = "".join(c for c in task.playlist_title if c not in r'\\/:*?"<>|').strip()
        if not safe_pl:
            return None
        return os.path.join(task.output_dir, safe_pl)

    def _playlist_scan(task, limit=200):
        scan_dir = _playlist_scan_dir(task)
        if not scan_dir or not os.path.isdir(scan_dir):
            return []

        ext = ".mp4" if getattr(task, "dl_type", "audio") == "video" else ".mp3"
        out = []
        try:
            for name in os.listdir(scan_dir):
                if not name.lower().endswith(ext):
                    continue
                full = os.path.join(scan_dir, name)
                if os.path.isfile(full):
                    out.append((os.path.getmtime(full), full, name))
        except Exception:
            return []

        out.sort(key=lambda x: x[0], reverse=True)  # newest first
        return out[:limit]

    # If some playlist tasks missed filepath during conversion resolution,
    # scan the playlist output folder so the ZIP is still complete.
    task_file_map = {}
    for task in tasks:
        if task.filepath and os.path.exists(task.filepath):
            task_file_map[task.id] = task.filepath
            continue

        scanned = _playlist_scan(task)
        if scanned:
            task_file_map[task.id] = scanned[0][1]

    temp_zip = tempfile.NamedTemporaryFile(delete=False, prefix="ytmp3_", suffix=".zip")
    temp_zip_path = temp_zip.name
    temp_zip.close()

    try:
        with zipfile.ZipFile(temp_zip_path, "w") as zf:
            used_names = set()
            for task in tasks:
                filepath = task_file_map.get(task.id)
                if filepath and os.path.exists(filepath):
                    arcname = task.filename or os.path.basename(filepath)
                    if arcname in used_names:
                        stem, dot, ext = arcname.rpartition(".")
                        n = 2
                        while f"{stem} ({n}).{ext}" in used_names:
                            n += 1
                        arcname = f"{stem} ({n}).{ext}" if dot else f"{arcname} ({n})"
                    used_names.add(arcname)
                    zf.write(filepath, arcname)

        return Response(
            stream_and_delete(temp_zip_path, original_tasks=tasks),
            headers={
                "Content-Disposition": f"attachment; {_safe_disposition(safe_title + '.zip')}",
                "Content-Type": "application/zip",
            },
        )
    except Exception as e:
        app.logger.error(f"Error creating ZIP: {e}")
        return jsonify({"error": "Failed to create ZIP archive"}), 500



# Trust headers from Cloudflare / Reverse Proxies (important for HTTPS routing)
if config.ENABLE_PROXY_FIX:
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# ─── Entry Point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    try:
        from waitress import serve
        threads = int(os.environ.get("WAITRESS_THREADS", "8"))
        print(f"\n  [YT-MP3] Production WSGI server (Waitress) running at http://{config.HOST}:{config.PORT}")
        print("           (ProxyFix enabled for Cloudflare Zero Trust)\n")
        serve(app, host=config.HOST, port=config.PORT, threads=threads)
    except ImportError:
        print(f"\n  [YT-MP3] Dev Downloader running at http://{config.HOST}:{config.PORT}\n")
        app.run(host=config.HOST, port=config.PORT, debug=False)

