"""Extra Admin panel API routes (blueprint) + loopback-only internal API.

Sections:
  * Overview (health summary for the dashboard home tab)
  * Customize (persistent site settings via site_settings.py)
  * API keys (management for the Rust public API service)
  * Queue (all visitors' live download tasks, cancel / remove)
  * Cache (Ghana Music library status + refresh / deep-cache / MP3 filler jobs)
  * Logs (tail of app / supervisor logs, admin activity trail)
  * Security (change admin password, invalidate sessions, diagnostics)
  * Internal API (/api/_internal/v1/*) consumed only by the Rust service on
    loopback; requires the X-Internal-Token header and a loopback client.
"""
import hmac
import json
import logging
import os
import platform
import re
import shutil
import sys
import tempfile
import threading
import time
from collections import Counter, deque
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests as _requests
from flask import Blueprint, Response, jsonify, request, session

import admin_auth
import admin_log
import api_keys
import cache_db
import config
import engine
import site_settings
import yt_auth
from halmblog import (
    build_cache, fill_missing_mp3s, get_total_pages, get_total_songs,
    mp3_filler_blocked, resume_deep_cache,
)

logger = logging.getLogger(__name__)

admin_bp = Blueprint("admin_extra", __name__)

_BOOT_TIME = time.time()
_CACHE_INFO = {"ts": 0.0, "data": None}
_CACHE_INFO_LOCK = threading.Lock()
_RUST_INFO = {"ts": 0.0, "ok": False, "detail": ""}
_RUST_INFO_LOCK = threading.Lock()

# Background job state for Cache tab buttons (in-memory, resets on restart).
_CACHE_JOBS = {}
_CACHE_JOBS_LOCK = threading.Lock()


# ─── Shared helpers ──────────────────────────────────────────────────────────
def _guard():
    """Admin API guard (same semantics as app._admin_api_guard)."""
    if admin_auth.panel_locked():
        return jsonify({"error": "Admin panel is locked — set ADMIN_PASSWORD on the server."}), 403
    if not session.get("is_admin"):
        return jsonify({"error": "Admin login required."}), 401
    try:
        epoch = int(session.get("admin_epoch", -1))
    except (TypeError, ValueError):
        epoch = -1
    if epoch != admin_auth.session_epoch():
        session.clear()
        return jsonify({"error": "Session expired — log in again."}), 401
    return None


def _client_ip():
    for header in ("CF-Connecting-IP", "True-Client-IP"):
        value = request.headers.get(header, "").strip()
        if value:
            return value
    return request.remote_addr or "unknown"


def _clean(value, max_len=100):
    return str(value or "").strip()[:max_len]


def _disk_free(path):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


# ─── Cache + Rust service status summaries (short TTL cache) ─────────────────
def _cache_summary(force=False):
    now = time.time()
    with _CACHE_INFO_LOCK:
        if not force and _CACHE_INFO["data"] is not None and now - _CACHE_INFO["ts"] < 12:
            return dict(_CACHE_INFO["data"])
    summary = {
        "songs": 0, "pages": 1, "last_updated": None, "max_page": None,
        "backend": "postgres" if getattr(cache_db, "USE_POSTGRES", False) else "sqlite",
        "db_bytes": None, "background_jobs": not config.DISABLE_BACKGROUND_JOBS,
    }
    try:
        data = cache_db.load_cache() or {}
        songs = data.get("songs") or []
        summary["songs"] = len(songs)
        summary["last_updated"] = data.get("last_updated") or None
        summary["max_page"] = data.get("max_page")
        summary["pages"] = max(1, (len(songs) + 19) // 20) if songs else get_total_pages()
    except Exception as e:
        logger.debug("cache summary failed: %s", e)
    try:
        if not getattr(cache_db, "USE_POSTGRES", False):
            if os.path.isfile(cache_db.DB_PATH):
                summary["db_bytes"] = os.path.getsize(cache_db.DB_PATH)
    except OSError:
        pass
    with _CACHE_INFO_LOCK:
        _CACHE_INFO["ts"] = now
        _CACHE_INFO["data"] = summary
    return dict(summary)


def _rust_info(force=False):
    """Probe the Rust public API service health endpoint (short TTL)."""
    now = time.time()
    with _RUST_INFO_LOCK:
        if not force and now - _RUST_INFO["ts"] < 5:
            return {"ok": _RUST_INFO["ok"], "detail": _RUST_INFO["detail"],
                    "upstream": config.PUBLIC_API_UPSTREAM}
    ok, detail = False, ""
    configured = None
    try:
        r = _requests.get(config.PUBLIC_API_UPSTREAM + "/health", timeout=1.5)
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code == 200 and isinstance(body, dict):
            ok = True
            detail = str(body.get("service") or "ytvid-api")
            configured = bool(body.get("configured", True))
        else:
            detail = f"HTTP {r.status_code}"
    except Exception as e:
        detail = str(e)[:120]
    if ok and configured is False:
        # Rust gateway is up but API_INTERNAL_TOKEN is missing on one side.
        detail = "ytvid-api (internal token not configured)"
    with _RUST_INFO_LOCK:
        _RUST_INFO.update({"ts": now, "ok": ok, "detail": detail})
    return {"ok": ok, "detail": detail, "configured": configured,
            "upstream": config.PUBLIC_API_UPSTREAM}


def _queue_summary():
    tasks = engine.get_all_tasks()
    counts = Counter(t.get("status", "") for t in tasks)
    return {
        "active": engine.queue_size(),
        "max": config.MAX_QUEUE_SIZE,
        "max_concurrent": config.MAX_CONCURRENT_DOWNLOADS,
        "total_tracked": len(tasks),
        "counts": dict(counts),
    }


# ─── Overview ────────────────────────────────────────────────────────────────
@admin_bp.route("/api/admin/overview")
def admin_overview():
    blocked = _guard()
    if blocked:
        return blocked
    uptime = round(time.time() - _BOOT_TIME, 1)
    s = site_settings.get()
    return jsonify({
        "version": config.VERSION,
        "uptime_seconds": uptime,
        "site": {
            "site_name": s.get("site_name"),
            "tagline": s.get("tagline"),
            "maintenance_enabled": bool(s.get("maintenance_enabled")),
            "announcement_enabled": bool(s.get("announcement_enabled")),
            "updated_at": s.get("updated_at"),
        },
        "youtube": yt_auth.public_status(),
        "queue": _queue_summary(),
        "cache": _cache_summary(),
        "api": {
            "service": _rust_info(),
            "keys": api_keys.stats(),
            "internal_token_configured": bool(config.API_INTERNAL_TOKEN),
        },
        "security": admin_auth.describe(),
        "activity": admin_log.recent(6),
        "system": {
            "disk_free_bytes": _disk_free(config.DEFAULT_DOWNLOAD_DIR),
            "platform": platform.system(),
            "python": platform.python_version(),
            "background_jobs": not config.DISABLE_BACKGROUND_JOBS,
            "proxy_routes": len(engine._proxy_rotation()),
            "ytdlp_cookiefile": bool(engine._resolve_cookie_file()),
        },
    })


# ─── Customize (persistent site settings) ────────────────────────────────────
@admin_bp.route("/api/admin/settings", methods=["GET", "PUT"])
def admin_settings():
    blocked = _guard()
    if blocked:
        return blocked
    if request.method == "GET":
        return jsonify({
            "settings": site_settings.get(),
            "defaults": site_settings.DEFAULTS,
            "quality_options": list(config.QUALITY_OPTIONS.keys()),
        })
    data = request.get_json(silent=True)
    if isinstance(data, dict) and isinstance(data.get("settings"), dict):
        data = data["settings"]
    if not isinstance(data, dict):
        return jsonify({"error": "Settings must be a JSON object."}), 400
    changed = [k for k in data if k in site_settings.DEFAULTS and k != "updated_at"]
    try:
        updated = site_settings.update(data, partial=True)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    config.DEFAULT_QUALITY = updated["default_quality"]
    admin_log.log("settings", f"Updated customization ({', '.join(changed[:8]) or 'no changes'})")
    return jsonify({"settings": updated, "saved": True})


@admin_bp.route("/api/admin/settings/reset", methods=["POST"])
def admin_settings_reset():
    blocked = _guard()
    if blocked:
        return blocked
    updated = site_settings.restore_defaults()
    config.DEFAULT_QUALITY = updated["default_quality"]
    admin_log.log("settings", "Restored default site customization")
    return jsonify({"settings": updated, "saved": True})


# ─── API keys (for the Rust public API) ──────────────────────────────────────
def _api_payload(extra=None):
    out = {
        "keys": api_keys.list_keys(),
        "stats": api_keys.stats(),
        "service": _rust_info(),
    }
    if extra:
        out.update(extra)
    return out


@admin_bp.route("/api/admin/api-keys", methods=["GET", "POST"])
def admin_api_keys():
    blocked = _guard()
    if blocked:
        return blocked
    if request.method == "GET":
        return jsonify(_api_payload())
    data = request.get_json(silent=True) or {}
    try:
        raw_key, meta = api_keys.create_key(
            data.get("name", ""),
            rate_limit_per_min=data.get("rate_limit_per_min"),
            rate_limit_per_day=data.get("rate_limit_per_day"),
            max_urls=data.get("max_urls"),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    admin_log.log("api", f"Created API key '{meta['name']}' ({meta['prefix']}…, {meta['rate_limit_per_min']}/min, {meta['rate_limit_per_day']}/day, {meta['max_urls']} URLs)")
    # The raw key is returned exactly once and never logged or stored.
    return jsonify(_api_payload({"key": raw_key, "meta": meta}))


@admin_bp.route("/api/admin/api-keys/<key_id>", methods=["PATCH", "DELETE"])
def admin_api_key_item(key_id):
    blocked = _guard()
    if blocked:
        return blocked
    key_id = _clean(key_id, 40)
    if request.method == "DELETE":
        if not api_keys.delete_key(key_id):
            return jsonify({"error": "API key not found."}), 404
        admin_log.log("api", f"Deleted API key record {key_id}")
        return jsonify(_api_payload({"deleted": key_id}))
    data = request.get_json(silent=True) or {}
    try:
        meta = api_keys.update_key(
            key_id,
            rate_limit_per_min=data.get("rate_limit_per_min"),
            rate_limit_per_day=data.get("rate_limit_per_day"),
            max_urls=data.get("max_urls"),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if meta is None:
        return jsonify({"error": "API key not found."}), 404
    admin_log.log("api", f"Updated API key '{meta['name']}' limits ({meta['rate_limit_per_min']}/min, {meta['rate_limit_per_day']}/day, {meta['max_urls']} URLs)")
    return jsonify(_api_payload({"meta": meta}))


@admin_bp.route("/api/admin/api-keys/<key_id>/revoke", methods=["POST"])
def admin_api_key_revoke(key_id):
    blocked = _guard()
    if blocked:
        return blocked
    meta = api_keys.revoke_key(_clean(key_id, 40))
    if meta is None:
        return jsonify({"error": "API key not found."}), 404
    admin_log.log("api", f"Revoked API key '{meta['name']}' ({meta['prefix']}…)")
    return jsonify(_api_payload({"meta": meta}))


@admin_bp.route("/api/admin/api-status", methods=["GET"])
def admin_api_status():
    blocked = _guard()
    if blocked:
        return blocked
    return jsonify({
        "service": _rust_info(force=True),
        "keys": api_keys.stats(),
        "internal_token_configured": bool(config.API_INTERNAL_TOKEN),
    })


# ─── Queue (all visitors) ────────────────────────────────────────────────────
@admin_bp.route("/api/admin/queue", methods=["GET"])
def admin_queue():
    blocked = _guard()
    if blocked:
        return blocked
    tasks = engine.get_all_tasks()
    tasks.sort(key=lambda t: t.get("created_at") or "", reverse=True)
    return jsonify({
        "tasks": tasks[:200],
        "summary": _queue_summary(),
        "max_active_per_user": config.MAX_ACTIVE_PER_USER,
        "downloads_per_hour": config.DOWNLOADS_PER_HOUR,
    })


@admin_bp.route("/api/admin/queue/<task_id>/<action>", methods=["POST"])
def admin_queue_action(task_id, action):
    blocked = _guard()
    if blocked:
        return blocked
    task_id = _clean(task_id, 40)
    task = engine.get_task(task_id)
    if not task:
        return jsonify({"error": "Task not found."}), 404
    if action == "cancel":
        if not engine.cancel_task(task_id):
            return jsonify({"error": "This task cannot be cancelled."}), 409
        admin_log.log("queue", f"Cancelled task {task_id} ({getattr(task, 'title', '')[:60]})")
        return jsonify({"success": True, "task": task.to_dict()})
    if action == "remove":
        if not engine.remove_task(task_id):
            return jsonify({"error": "Task could not be removed (cancel it first)."}), 409
        admin_log.log("queue", f"Removed task {task_id} from the queue list")
        return jsonify({"success": True})
    return jsonify({"error": "Unknown action."}), 400


@admin_bp.route("/api/admin/queue/clear-finished", methods=["POST"])
def admin_queue_clear_finished():
    blocked = _guard()
    if blocked:
        return blocked
    removed = 0
    for t in list(engine.active_downloads.values()):
        if t.status in ("done", "error") and not getattr(t, "filepath", ""):
            if engine.remove_task(t.id):
                removed += 1
    if removed:
        admin_log.log("queue", f"Cleared {removed} finished task(s) from the queue")
    return jsonify({"removed": removed, "summary": _queue_summary()})


# ─── Cache (Ghana Music library) ─────────────────────────────────────────────
def _job_public(job):
    if not job:
        return None
    return {k: job.get(k) for k in
            ("kind", "running", "started_at", "finished_at", "ok", "message")}


def _jobs_public():
    with _CACHE_JOBS_LOCK:
        return {k: _job_public(v) for k, v in _CACHE_JOBS.items() if v}


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _start_cache_job(kind, label, fn):
    """Run one cache job in a daemon thread; refuse if the same kind is running."""
    with _CACHE_JOBS_LOCK:
        existing = _CACHE_JOBS.get(kind)
        if existing and existing.get("running"):
            return None, "busy"
        job = {
            "kind": kind, "running": True, "started_at": _utc_now(),
            "finished_at": None, "ok": None, "message": f"{label} started…",
        }
        _CACHE_JOBS[kind] = job
    job_started = _job_public(job)     # snapshot while the job is queued/running

    def _runner():
        try:
            result = fn()
            ok, message = True, ""
            if kind == "refresh":
                ok = True
                message = f"Listing refresh finished — {result} total songs cached."
            elif kind == "deep":
                ok = True
                message = f"Deep cache finished — {result} new song(s) added."
            elif kind == "mp3":
                ok = True
                message = f"MP3 filler finished — {result} MP3 link(s) found."
            else:
                message = str(result)
        except Exception as e:
            ok, message = False, f"{label} failed: {str(e)[:180]}"
            logger.warning("Admin cache job %s failed: %s", kind, e)
        with _CACHE_JOBS_LOCK:
            job.update({"running": False, "finished_at": _utc_now(), "ok": ok, "message": message})
        with _CACHE_INFO_LOCK:
            _CACHE_INFO["ts"] = 0.0
        admin_log.log("cache", message)

    threading.Thread(target=_runner, daemon=True, name=f"admin-cache-{kind}").start()
    return job_started, None


@admin_bp.route("/api/admin/cache", methods=["GET"])
def admin_cache():
    blocked = _guard()
    if blocked:
        return blocked
    return jsonify({
        "cache": _cache_summary(force=True),
        "jobs": _jobs_public(),
        "mp3_blocked": bool(mp3_filler_blocked()),
        "total_songs": get_total_songs(),
        "total_pages": get_total_pages(),
    })


def _int_in_range(data, key, default, lo, hi):
    """Strict integer option parser for admin POST bodies."""
    value = data.get(key, default)
    if isinstance(value, bool):
        raise ValueError
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError
    if number < lo or number > hi:
        raise ValueError
    return number


@admin_bp.route("/api/admin/cache/<job>/start", methods=["POST"])
def admin_cache_start(job):
    blocked = _guard()
    if blocked:
        return blocked
    data = request.get_json(silent=True) or {}
    if job == "refresh":
        try:
            pages = _int_in_range(data, "pages", 3, 1, 10)
        except ValueError:
            return jsonify({"error": "pages must be a number between 1 and 10."}), 400
        started, err = _start_cache_job(
            "refresh", "Listing refresh", lambda: len(build_cache(max_pages=pages).get("songs", [])))
    elif job == "deep":
        try:
            pages = _int_in_range(data, "pages", 50, 1, 200)
        except ValueError:
            return jsonify({"error": "pages must be a number between 1 and 200."}), 400
        def _deep():
            count = resume_deep_cache(max_pages=pages)
            if count == 0:
                raise RuntimeError("crawler already running or no new pages available")
            return count
        started, err = _start_cache_job("deep", "Deep cache", _deep)
    elif job == "mp3":
        try:
            limit = _int_in_range(data, "limit", 25, 1, 200)
        except ValueError:
            return jsonify({"error": "limit must be a number between 1 and 200."}), 400
        started, err = _start_cache_job("mp3", "MP3 filler", lambda: fill_missing_mp3s(limit=limit))
    else:
        return jsonify({"error": "Unknown cache job."}), 404
    if err == "busy":
        return jsonify({"error": "That job is already running. Wait for it to finish.", "jobs": _jobs_public()}), 409
    admin_log.log("cache", f"Started {job} cache job")
    return jsonify({"started": True, "job": started, "jobs": _jobs_public()}), 202


# ─── Logs ────────────────────────────────────────────────────────────────────
_KEY_PATTERN = re.compile(r"yts_live_[0-9a-fA-F]{8,}")


def _log_sources():
    supervisor_out = "/var/log/ytvid.out.log"
    supervisor_err = "/var/log/ytvid.err.log"
    return {
        "app": ("Application log", config.LOG_FILE),
        "out": ("Service output", supervisor_out),
        "err": ("Service errors", supervisor_err),
    }


def _tail(path, lines):
    try:
        size = os.path.getsize(path)
    except OSError:
        return []
    lines = max(5, min(int(lines), 300))
    try:
        with open(path, "rb") as f:
            f.seek(max(0, size - 64 * 1024))
            raw = f.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    out = [_KEY_PATTERN.sub("yts_live_***", ln.rstrip("\r")) for ln in raw.splitlines()[-lines:]]
    return out


@admin_bp.route("/api/admin/logs")
def admin_logs():
    blocked = _guard()
    if blocked:
        return blocked
    source = _clean(request.args.get("source", "app"), 12)
    try:
        lines = max(10, min(int(request.args.get("lines", 120)), 300))
    except (TypeError, ValueError):
        lines = 120
    if source == "activity":
        return jsonify({
            "source": "activity",
            "sources": [{"id": "activity", "label": "Admin activity", "exists": True, "size": None}],
            "entries": admin_log.recent(80),
            "lines": [],
        })
    sources = _log_sources()
    if source not in sources:
        source = "app"
    listing = []
    for sid, (label, path) in sources.items():
        try:
            st = os.stat(path)
            listing.append({"id": sid, "label": label, "exists": True, "size": st.st_size})
        except OSError:
            listing.append({"id": sid, "label": label, "exists": False, "size": None})
    listing.append({"id": "activity", "label": "Admin activity", "exists": True, "size": None})
    return jsonify({
        "source": source,
        "sources": listing,
        "lines": _tail(sources[source][1], lines),
    })


@admin_bp.route("/api/admin/logs/activity/clear", methods=["POST"])
def admin_logs_activity_clear():
    blocked = _guard()
    if blocked:
        return blocked
    admin_log.clear()
    admin_log.log("security", f"Admin activity log cleared from {_client_ip()}")
    return jsonify({"success": True, "entries": admin_log.recent(80)})


# ─── Security ────────────────────────────────────────────────────────────────
def _security_info():
    info = admin_auth.describe()
    info["session_cookie_secure"] = bool(getattr(config, "SESSION_COOKIE_SECURE", False))
    info["site_password_enabled"] = bool(config.SITE_PASSWORD)
    info["internal_token_configured"] = bool(config.API_INTERNAL_TOKEN)
    info["youtube_connected"] = bool(yt_auth.status().get("connected"))
    info["proxy_routes"] = len(engine._proxy_rotation())
    info["download_dir"] = config.DEFAULT_DOWNLOAD_DIR
    info["python"] = platform.python_version()
    return info


@admin_bp.route("/api/admin/security")
def admin_security():
    blocked = _guard()
    if blocked:
        return blocked
    return jsonify({"security": _security_info()})


@admin_bp.route("/api/admin/password", methods=["POST"])
def admin_password_change():
    blocked = _guard()
    if blocked:
        return blocked
    data = request.get_json(silent=True) or {}
    current = str(data.get("current_password") or "")
    new = str(data.get("new_password") or "")
    ip = _client_ip()
    try:
        epoch = admin_auth.set_password(current, new)
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    session["admin_epoch"] = epoch      # keep this session logged in
    admin_log.log("security", f"Admin password changed from {ip} — other sessions signed out")
    return jsonify({"success": True, "security": _security_info()})


@admin_bp.route("/api/admin/password/reset-env", methods=["POST"])
def admin_password_reset_env():
    blocked = _guard()
    if blocked:
        return blocked
    data = request.get_json(silent=True) or {}
    ip = _client_ip()
    try:
        epoch = admin_auth.reset_to_env(str(data.get("current_password") or ""))
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    session["admin_epoch"] = epoch
    admin_log.log("security", f"Admin password reset to server ADMIN_PASSWORD from {ip}")
    return jsonify({"success": True, "security": _security_info()})


@admin_bp.route("/api/admin/sessions/revoke", methods=["POST"])
def admin_sessions_revoke():
    blocked = _guard()
    if blocked:
        return blocked
    data = request.get_json(silent=True) or {}
    if not admin_auth.verify_password(str(data.get("password") or "")):
        return jsonify({"error": "Current admin password is incorrect."}), 403
    epoch = admin_auth.bump_session_epoch()
    session["admin_epoch"] = epoch      # this session stays signed in
    admin_log.log("security", f"Signed out every other admin session (requested from {_client_ip()})")
    return jsonify({"success": True, "security": _security_info()})


# ─── Internal API for the Rust service (loopback + X-Internal-Token only) ────
_YT_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")


def _internal_guard():
    token = config.API_INTERNAL_TOKEN or ""
    if not token:
        return jsonify({"error": "Public API is not configured on the server."}), 503
    supplied = request.headers.get("X-Internal-Token", "")
    if not hmac.compare_digest(supplied.encode("utf-8"), token.encode("utf-8")):
        return jsonify({"error": "Forbidden."}), 403
    addr = (request.remote_addr or "").strip()
    if addr not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
        return jsonify({"error": "Forbidden."}), 403
    return None


def _is_youtube_url(raw):
    try:
        p = urlsplit(str(raw or "").strip())
    except (TypeError, ValueError):
        return False
    if p.scheme not in ("http", "https"):
        return False
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return any(host == h or host.endswith("." + h) for h in _YT_HOSTS)


def _api_client_label():
    key_id = _clean(request.headers.get("X-Api-Key-Id", "unknown"), 40)
    key_id = re.sub(r"[^a-zA-Z0-9_\-]", "", key_id) or "unknown"
    return "api:" + key_id


def _internal_maintenance():
    s = site_settings.get()
    if not s.get("maintenance_enabled"):
        return None
    return jsonify({"error": s.get("maintenance_text") or "Service is in maintenance mode.",
                    "maintenance": True, "title": s.get("maintenance_title") or "Maintenance"}), 503


@admin_bp.route("/api/_internal/v1/download", methods=["POST"])
def internal_v1_download():
    blocked = _internal_guard()
    if blocked:
        return blocked
    paused = _internal_maintenance()
    if paused:
        return paused
    data = request.get_json(silent=True) or {}
    url = _clean(data.get("url"), 2048)
    if not url or not _is_youtube_url(url):
        return jsonify({"error": "url must be a valid YouTube link (youtube.com or youtu.be)."}), 400
    fmt = _clean(data.get("format") or data.get("dl_type") or "audio", 10).lower()
    if fmt not in ("audio", "video"):
        return jsonify({"error": "format must be 'audio' or 'video'."}), 400
    if fmt == "audio":
        quality = str(data.get("quality") or config.DEFAULT_QUALITY)
        if quality not in config.QUALITY_OPTIONS:
            return jsonify({"error": "quality for audio must be 128, 192 or 320."}), 400
    else:
        quality = _clean(data.get("quality") or "best", 12)
        if not re.fullmatch(r"[a-zA-Z0-9+]{1,12}", quality):
            quality = "best"
    trim_start = engine.validate_trim(data.get("trim_start"))
    trim_end = engine.validate_trim(data.get("trim_end"))
    if (data.get("trim_start") and not trim_start) or (data.get("trim_end") and not trim_end):
        return jsonify({"error": "trim_start / trim_end must look like mm:ss or hh:mm:ss."}), 400
    if engine.queue_size() >= config.MAX_QUEUE_SIZE:
        return jsonify({"error": "The server queue is full. Try again shortly."}), 429

    client = _api_client_label()
    token = engine.current_client.set(client)
    try:
        tasks = engine.start_download(
            url, quality=quality, trim_start=trim_start, trim_end=trim_end, dl_type=fmt)
    except Exception as e:
        logger.warning("API download failed for %s: %s", client, e)
        return jsonify({"error": "Could not start the download. Try again shortly."}), 502
    finally:
        engine.current_client.reset(token)
    if not tasks:
        return jsonify({"error": "Could not start the download (no downloadable tracks found)."}), 502
    logger.info("API download via %s: %s -> %d task(s)", client, url[:120], len(tasks))
    return jsonify({
        "success": True,
        "task_id": tasks[0].id,
        "task_ids": [t.id for t in tasks],
        "tasks": [t.to_dict() for t in tasks],
    })


@admin_bp.route("/api/_internal/v1/tasks/<task_id>")
def internal_v1_task(task_id):
    blocked = _internal_guard()
    if blocked:
        return blocked
    client = _api_client_label()
    task = engine.get_task(_clean(task_id, 40))
    if not task or task.client_id != client:
        return jsonify({"error": "Task not found."}), 404
    return jsonify({"task": task.to_dict()})


@admin_bp.route("/api/_internal/v1/search", methods=["POST"])
def internal_v1_search():
    blocked = _internal_guard()
    if blocked:
        return blocked
    paused = _internal_maintenance()
    if paused:
        return paused
    data = request.get_json(silent=True) or {}
    query = _clean(data.get("query"), 160)
    if not query:
        return jsonify({"error": "query is required."}), 400
    try:
        max_results = max(1, min(20, int(data.get("max_results", 10))))
    except (TypeError, ValueError):
        max_results = 10
    try:
        results = engine.search_youtube(query, max_results=max_results)
    except Exception as e:
        logger.warning("API search failed: %s", e)
        return jsonify({"error": "Search is temporarily unavailable. Try again shortly."}), 502
    return jsonify({"query": query, "results": results})


@admin_bp.route("/api/_internal/v1/info", methods=["POST"])
def internal_v1_info():
    blocked = _internal_guard()
    if blocked:
        return blocked
    data = request.get_json(silent=True) or {}
    url = _clean(data.get("url"), 2048)
    if not url or not _is_youtube_url(url):
        return jsonify({"error": "url must be a valid YouTube link (youtube.com or youtu.be)."}), 400
    info = engine.probe_url(url)
    if isinstance(info, dict) and info.get("error"):
        return jsonify({"error": str(info["error"])[:200]}), 502
    return jsonify({"info": info if isinstance(info, dict) else {}})


@admin_bp.route("/api/_internal/v1/stats")
def internal_v1_stats():
    blocked = _internal_guard()
    if blocked:
        return blocked
    s = site_settings.get()
    return jsonify({
        "version": config.VERSION,
        "site_name": s.get("site_name"),
        "maintenance": bool(s.get("maintenance_enabled")),
        "maintenance_title": s.get("maintenance_title") if s.get("maintenance_enabled") else None,
        "queue_size": engine.queue_size(),
        "queue_max": config.MAX_QUEUE_SIZE,
        "cache_songs": get_total_songs(),
        "youtube_connected": bool(yt_auth.public_status().get("connected")),
    })


# ─── Public API proxy: /api/v1/* → Rust service (loopback) ───────────────────
@admin_bp.route("/api/v1", defaults={"subpath": ""}, methods=["GET", "POST"])
@admin_bp.route("/api/v1/<path:subpath>", methods=["GET", "POST"])
def public_api_proxy(subpath):
    """Forward public API calls to the Rust gateway (ytvid-api).

    The Rust service is the only component that authenticates API keys and
    enforces rate limits; it talks back to Flask's loopback `/api/_internal/v1`
    endpoints with the shared X-Internal-Token.
    """
    upstream = (getattr(config, "PUBLIC_API_UPSTREAM", "") or "").rstrip("/")
    if not upstream:
        return jsonify({"error": "Public API is not configured on the server."}), 503
    url = f"{upstream}/v1/{subpath}"
    if request.query_string:
        url += "?" + request.query_string.decode("latin-1")
    fwd_headers = {"Accept": "application/json"}
    for name in ("Authorization", "X-API-Key", "Content-Type"):
        value = request.headers.get(name)
        if value:
            fwd_headers[name] = value
    try:
        resp = _requests.request(
            request.method, url, data=request.get_data() or None,
            headers=fwd_headers, timeout=50,
        )
    except _requests.RequestException as e:
        logger.warning("Public API gateway unreachable: %s", e)
        return jsonify({"error": "Public API service is offline. Try again shortly."}), 503
    out_headers = {"Cache-Control": "no-store"}
    for name in ("Retry-After", "X-RateLimit-Limit-Minute", "X-RateLimit-Remaining-Minute",
                 "X-RateLimit-Limit-Day", "X-RateLimit-Remaining-Day"):
        if resp.headers.get(name):
            out_headers[name] = resp.headers[name]
    return Response(
        resp.content, status=resp.status_code,
        content_type=resp.headers.get("Content-Type", "application/json"),
        headers=out_headers,
    )
