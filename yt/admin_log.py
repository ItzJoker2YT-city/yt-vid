"""Admin activity log (who did what, when) — non-sensitive audit trail.

Only stores actions performed inside the Admin panel (login, password change,
API key created/revoked, settings saved, cache jobs, queue actions...). Never
stores cookie values, API keys or passwords. Capped at MAX_ENTRIES.
"""
import json
import os
import threading
from datetime import datetime, timezone

import config

MAX_ENTRIES = 120
_LOCK = threading.RLock()


def _file_path():
    return getattr(config, "ADMIN_ACTIVITY_FILE",
                   os.path.join(config.BASE_DIR, "data", "admin_activity.json"))


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load():
    try:
        with open(_file_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        entries = data.get("entries") if isinstance(data, dict) else None
        return entries if isinstance(entries, list) else []
    except (OSError, ValueError):
        return []


def log(kind, message):
    """Append one audit entry (kind is a short slug like 'login')."""
    entry = {
        "at": _utc_now(),
        "kind": str(kind or "event")[:24],
        "message": str(message or "")[:240],
    }
    with _LOCK:
        entries = _load()
        entries.append(entry)
        entries = entries[-MAX_ENTRIES:]
        path = _file_path()
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump({"entries": entries}, f, indent=2, ensure_ascii=False)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, path)
        except OSError:
            pass
    return entry


def recent(limit=30):
    """Newest-first audit entries."""
    try:
        limit = max(1, min(int(limit), MAX_ENTRIES))
    except (TypeError, ValueError):
        limit = 30
    with _LOCK:
        return list(reversed(_load()[-limit:]))


def clear():
    with _LOCK:
        path = _file_path()
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump({"entries": []}, f)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, path)
        except OSError:
            pass
