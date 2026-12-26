"""Public API key management for the Rust public API service (Admin → API tab).

Keys are stored hashed (SHA-256) in `config.API_KEYS_FILE`; the raw key
(`yts_live_<40 hex>`) is shown once at creation and cannot be recovered later.
Rate limits and usage counting are enforced by the Rust service, which reads
the keys file and writes `config.API_USAGE_FILE`.
"""
import hashlib
import json
import logging
import os
import secrets
import threading
import time
from datetime import datetime, timezone

import config

logger = logging.getLogger(__name__)

KEY_PREFIX = "yts_live_"
MAX_KEYS = 50
_LOCK = threading.RLock()

LIMITS = {
    "rate_limit_per_min": (1, 600, 30),
    "rate_limit_per_day": (1, 100000, 500),
    "max_urls": (1, 25, 5),
}


def _keys_path():
    return getattr(config, "API_KEYS_FILE",
                   os.path.join(config.BASE_DIR, "data", "api_keys.json"))


def _usage_path():
    return getattr(config, "API_USAGE_FILE",
                   os.path.join(config.BASE_DIR, "data", "api_usage.json"))


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write(path, data):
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


def _load_keys():
    try:
        with open(_keys_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        keys = data.get("keys") if isinstance(data, dict) else None
        return [k for k in keys if isinstance(k, dict)] if isinstance(keys, list) else []
    except (OSError, ValueError):
        return []


def _save_keys(keys):
    _atomic_write(_keys_path(), {"keys": keys})


def _load_usage():
    try:
        with open(_usage_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        usage = data.get("keys") if isinstance(data, dict) else None
        return usage if isinstance(usage, dict) else {}
    except (OSError, ValueError):
        return {}


def _hash_key(raw_key):
    return hashlib.sha256(str(raw_key).encode("utf-8")).hexdigest()


def _today_epoch():
    return int(time.time() // 86400)


def _clamp(name, value):
    lo, hi, default = LIMITS[name]
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number between {lo} and {hi}.")
    if n < lo or n > hi:
        raise ValueError(f"{name} must be between {lo} and {hi}.")
    return n


def _io_from_epoch(epoch):
    try:
        return datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError):
        return None


def _format_usage(entry, today_epoch):
    if not isinstance(entry, dict):
        return {"today": 0, "total": 0, "last_used_at": None}
    try:
        total = int(entry.get("total", 0))
    except (TypeError, ValueError):
        total = 0
    today = 0
    if entry.get("day_epoch") == today_epoch:
        try:
            today = int(entry.get("day_count", 0))
        except (TypeError, ValueError):
            today = 0
    last = entry.get("last_used_at")
    last_iso = _io_from_epoch(last) if isinstance(last, (int, float)) else (last if isinstance(last, str) else None)
    return {"today": today, "total": total, "last_used_at": last_iso}


def _public_key(meta, usage=None, today_epoch=None):
    """Key metadata safe to return to the admin UI (no hash, no raw key)."""
    revoked = bool(meta.get("revoked_at"))
    return {
        "id": meta.get("id", ""),
        "name": meta.get("name", ""),
        "prefix": meta.get("prefix", ""),
        "created_at": meta.get("created_at"),
        "revoked_at": meta.get("revoked_at"),
        "active": not revoked,
        "rate_limit_per_min": meta.get("rate_limit_per_min", LIMITS["rate_limit_per_min"][2]),
        "rate_limit_per_day": meta.get("rate_limit_per_day", LIMITS["rate_limit_per_day"][2]),
        "max_urls": meta.get("max_urls", LIMITS["max_urls"][2]),
        "usage": _format_usage((usage or {}).get(meta.get("id")), today_epoch if today_epoch is not None else _today_epoch()),
    }


def list_keys():
    """All keys (active + revoked) with usage, newest first."""
    usage = _load_usage()
    today = _today_epoch()
    keys = [_public_key(k, usage, today) for k in _load_keys() if k.get("id")]
    keys.sort(key=lambda k: k.get("created_at") or "", reverse=True)
    return keys


def create_key(name, rate_limit_per_min=None, rate_limit_per_day=None, max_urls=None):
    """Create a new API key. Returns (raw_key, public_meta) — raw shown once."""
    name = str(name or "").strip()
    if not name:
        raise ValueError("Give the key a name (e.g. the app or person using it).")
    if len(name) > 40:
        raise ValueError("Key name is too long (max 40 characters).")
    per_min = _clamp("rate_limit_per_min", LIMITS["rate_limit_per_min"][2] if rate_limit_per_min in (None, "") else rate_limit_per_min)
    per_day = _clamp("rate_limit_per_day", LIMITS["rate_limit_per_day"][2] if rate_limit_per_day in (None, "") else rate_limit_per_day)
    urls = _clamp("max_urls", LIMITS["max_urls"][2] if max_urls in (None, "") else max_urls)

    with _LOCK:
        keys = _load_keys()
        active_count = sum(1 for k in keys if not k.get("revoked_at"))
        if active_count >= MAX_KEYS:
            raise ValueError(f"Key limit reached ({MAX_KEYS} active keys). Revoke or delete one first.")
        existing_ids = {k.get("id") for k in keys}
        existing_prefixes = {k.get("prefix") for k in keys}
        for _ in range(5):
            raw = KEY_PREFIX + secrets.token_hex(20)
            key_id = "key_" + secrets.token_hex(4)
            prefix = raw[:16]          # yts_live_ + 7 hex chars: enough to recognize
            if key_id not in existing_ids and prefix not in existing_prefixes:
                break
        else:
            raise ValueError("Could not allocate a unique key — try again.")
        meta = {
            "id": key_id,
            "name": name,
            "prefix": prefix,
            "hash": _hash_key(raw),
            "created_at": _utc_now(),
            "revoked_at": None,
            "rate_limit_per_min": per_min,
            "rate_limit_per_day": per_day,
            "max_urls": urls,
        }
        keys.append(meta)
        _save_keys(keys)
    return raw, _public_key(meta, {}, _today_epoch())


def update_key(key_id, rate_limit_per_min=None, rate_limit_per_day=None, max_urls=None):
    """Update rate limits for a key (revoked keys can be updated too)."""
    with _LOCK:
        keys = _load_keys()
        for k in keys:
            if k.get("id") == key_id:
                if rate_limit_per_min not in (None, ""):
                    k["rate_limit_per_min"] = _clamp("rate_limit_per_min", rate_limit_per_min)
                if rate_limit_per_day not in (None, ""):
                    k["rate_limit_per_day"] = _clamp("rate_limit_per_day", rate_limit_per_day)
                if max_urls not in (None, ""):
                    k["max_urls"] = _clamp("max_urls", max_urls)
                _save_keys(keys)
                return _public_key(k, _load_usage(), _today_epoch())
    return None


def revoke_key(key_id):
    """Revoke a key (kept in the list for audit; stops working immediately)."""
    with _LOCK:
        keys = _load_keys()
        for k in keys:
            if k.get("id") == key_id:
                if not k.get("revoked_at"):
                    k["revoked_at"] = _utc_now()
                    _save_keys(keys)
                return _public_key(k, _load_usage(), _today_epoch())
    return None


def delete_key(key_id):
    """Remove a key record permanently. Returns True when it existed."""
    with _LOCK:
        keys = _load_keys()
        kept = [k for k in keys if k.get("id") != key_id]
        if len(kept) == len(keys):
            return False
        _save_keys(kept)
    # Drop its usage counters too (best effort; Rust ignores unknown ids).
    try:
        with _LOCK:
            data = {}
            try:
                with open(_usage_path(), "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict) and isinstance(raw.get("keys"), dict):
                    data = raw
            except (OSError, ValueError):
                data = {}
            usage = data.get("keys") or {}
            if key_id in usage:
                usage.pop(key_id, None)
                _atomic_write(_usage_path(), {"keys": usage})
    except OSError:
        pass
    return True


def stats():
    """Summary numbers for the API tab + health endpoint."""
    keys = list_keys()
    active = [k for k in keys if k["active"]]
    revoked = [k for k in keys if not k["active"]]
    last_used = max((k["usage"]["last_used_at"] or "" for k in keys), default="") or None
    return {
        "total_keys": len(keys),
        "active_keys": len(active),
        "revoked_keys": len(revoked),
        "requests_today": sum(k["usage"]["today"] for k in keys),
        "requests_total": sum(k["usage"]["total"] for k in keys),
        "last_used_at": last_used,
        "max_keys": MAX_KEYS,
        "limits": {
            "rate_limit_per_min": list(LIMITS["rate_limit_per_min"][:2]),
            "rate_limit_per_day": list(LIMITS["rate_limit_per_day"][:2]),
            "max_urls": list(LIMITS["max_urls"][:2]),
        },
        "defaults": {
            "rate_limit_per_min": LIMITS["rate_limit_per_min"][2],
            "rate_limit_per_day": LIMITS["rate_limit_per_day"][2],
            "max_urls": LIMITS["max_urls"][2],
        },
    }
