"""Persistent site customization settings (Admin panel → Custom tab).

Stored as JSON in `config.SITE_SETTINGS_FILE` (data/site_settings.json, chmod 600,
gitignored). Missing file or missing keys fall back to DEFAULTS, so the site
always works before an admin ever saves anything.
"""
import copy
import json
import logging
import os
import threading
from datetime import datetime, timezone

import config

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()
_CACHE = {"mtime": None, "data": None}

DEFAULTS = {
    "site_name": "YT Studio",
    "tagline": "Your media workspace",
    # Homepage announcement banner
    "announcement_enabled": False,
    "announcement_type": "info",          # info | success | warning | danger
    "announcement_title": "",
    "announcement_text": "",
    # Availability note on the Downloader tab
    "availability_enabled": True,
    "availability_title": "YouTube access on this server is limited.",
    "availability_text": (
        "YouTube may block downloads from this server's IP. Direct Ghana Music "
        "MP3 links can still work; an admin can connect a YouTube account so "
        "downloads pass the sign-in check."
    ),
    "availability_admin_link": True,
    # Defaults for new downloads
    "default_dl_type": "audio",           # audio | video
    "default_quality": "320",             # 128 | 192 | 320
    # Maintenance mode (pauses new downloads + search, shows a banner)
    "maintenance_enabled": False,
    "maintenance_title": "Scheduled maintenance",
    "maintenance_text": "Downloads are paused right now. Please check back shortly.",
    "updated_at": None,
}

_TYPES = ("info", "success", "warning", "danger")
_STR_LIMITS = {
    "site_name": 40, "tagline": 80,
    "announcement_title": 80, "announcement_text": 400,
    "availability_title": 80, "availability_text": 280,
    "maintenance_title": 80, "maintenance_text": 280,
}
_BOOL_KEYS = (
    "announcement_enabled", "availability_enabled", "availability_admin_link",
    "maintenance_enabled",
)


def _file_path():
    return getattr(config, "SITE_SETTINGS_FILE",
                   os.path.join(config.BASE_DIR, "data", "site_settings.json"))


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _defaults():
    return copy.deepcopy(DEFAULTS)


def _read_file():
    path = _file_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _merge(stored):
    out = _defaults()
    for key in DEFAULTS:
        if key in stored and key != "updated_at":
            out[key] = stored[key]
    out["updated_at"] = stored.get("updated_at") if isinstance(stored.get("updated_at"), str) else None
    return out


def get():
    """Current settings merged over DEFAULTS (cached by file mtime)."""
    path = _file_path()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = None
    with _LOCK:
        if _CACHE["mtime"] == mtime and _CACHE["data"] is not None:
            return copy.deepcopy(_CACHE["data"])
        data = _merge(_read_file() if mtime is not None else {})
        _CACHE["mtime"] = mtime
        _CACHE["data"] = data
        return copy.deepcopy(data)


def public():
    """Settings safe for templates + the public /api/settings endpoint."""
    return get()


def _save(data):
    path = _file_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    with _LOCK:
        _CACHE["mtime"] = None
        _CACHE["data"] = None


def _clean_value(key, value):
    """Validate + normalize one field. Raises ValueError on bad input."""
    if key in _BOOL_KEYS:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        if isinstance(value, str) and value.strip().lower() in ("true", "1", "yes", "on", "false", "0", "no", "off"):
            return value.strip().lower() in ("true", "1", "yes", "on")
        raise ValueError(f"{key} must be true or false.")
    if key in _STR_LIMITS:
        if not isinstance(value, str):
            raise ValueError(f"{key} must be text.")
        text = value.replace("\r\n", "\n").strip()
        if len(text) > _STR_LIMITS[key]:
            raise ValueError(f"{key} is too long (max {_STR_LIMITS[key]} characters).")
        if key in ("site_name", "tagline") and not text:
            raise ValueError(f"{key} cannot be empty.")
        return text
    if key == "announcement_type":
        if value not in _TYPES:
            raise ValueError("announcement_type must be info, success, warning or danger.")
        return value
    if key == "default_dl_type":
        if value not in ("audio", "video"):
            raise ValueError("default_dl_type must be audio or video.")
        return value
    if key == "default_quality":
        value = str(value)
        if value not in config.QUALITY_OPTIONS:
            raise ValueError("default_quality must be one of 128, 192 or 320.")
        return value
    raise ValueError(f"Unknown setting: {key}")


def update(patch, partial=True):
    """Apply a (partial) settings patch, persist and return the full settings."""
    if not isinstance(patch, dict):
        raise ValueError("Settings must be a JSON object.")
    current = get()
    clean = {}
    for key, value in patch.items():
        if key not in DEFAULTS or key == "updated_at":
            if partial:
                continue
            raise ValueError(f"Unknown setting: {key}")
        clean[key] = _clean_value(key, value)

    # Cross-field sanity: don't publish an enabled banner with no content.
    merged = {**current, **clean}
    if merged.get("announcement_enabled") and not (merged.get("announcement_text") or "").strip():
        raise ValueError("Add announcement text before enabling the announcement banner.")
    if merged.get("maintenance_enabled") and not (merged.get("maintenance_text") or "").strip():
        raise ValueError("Add a maintenance message before enabling maintenance mode.")

    merged = {key: merged[key] for key in DEFAULTS}
    merged["updated_at"] = _utc_now()
    with _LOCK:
        _save(merged)
    return get()


def restore_defaults():
    """Reset every customization field to the built-in defaults."""
    data = _defaults()
    data["updated_at"] = _utc_now()
    with _LOCK:
        _save(data)
    return get()
