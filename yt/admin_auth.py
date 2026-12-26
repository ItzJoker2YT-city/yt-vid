"""Admin authentication: password verification + session epoch invalidation.

Password sources, in priority order:
  1. A password hash saved from the Admin panel (Security tab) in
     `config.ADMIN_AUTH_FILE` (data/admin_auth.json, chmod 600, PBKDF2-SHA256).
  2. `ADMIN_PASSWORD` (env var; falls back to SITE_PASSWORD when unset).

A saved password works without any environment variable (so a fresh server is
never locked out, while an unconfigured server still has no default password).
Changing the password or resetting to env bumps `session_epoch`, which
invalidates every existing admin session cookie (enforced by app.py).
"""
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
from datetime import datetime, timezone

import config

logger = logging.getLogger(__name__)

PBKDF2_ITERATIONS = 600_000
MIN_PASSWORD_LEN = 10
MAX_PASSWORD_LEN = 128
_LOCK = threading.RLock()


def _file_path():
    return getattr(config, "ADMIN_AUTH_FILE",
                   os.path.join(config.BASE_DIR, "data", "admin_auth.json"))


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load():
    try:
        with open(_file_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(state):
    path = _file_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def env_password():
    """Password from the server environment (empty when not set)."""
    return str(getattr(config, "ADMIN_PASSWORD", "") or "")


def _saved_record():
    rec = _load().get("password")
    if (isinstance(rec, dict) and rec.get("algo") == "pbkdf2_sha256"
            and isinstance(rec.get("salt"), str) and isinstance(rec.get("hash"), str)
            and isinstance(rec.get("iterations"), int) and rec["iterations"] > 0):
        return rec
    return None


def panel_locked():
    """True when no admin password exists from any source."""
    return _saved_record() is None and not env_password()


def source():
    if _saved_record() is not None:
        return "panel"
    if env_password():
        return "env"
    return "none"


def session_epoch():
    try:
        return int(_load().get("session_epoch", 0))
    except (TypeError, ValueError):
        return 0


def describe():
    """Non-secret info about the current password configuration."""
    state = _load()
    rec = _saved_record()
    return {
        "source": source(),
        "locked": panel_locked(),
        "env_password_available": bool(env_password()),
        "min_length": MIN_PASSWORD_LEN,
        "updated_at": state.get("updated_at") if isinstance(state.get("updated_at"), str) else None,
        "session_epoch": session_epoch(),
    }


def _hash_password(password, salt_hex, iterations):
    salt = bytes.fromhex(salt_hex)
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations).hex()


def verify_password(password):
    """Constant-time password check against the saved hash or env password."""
    if not isinstance(password, str) or not password:
        return False
    rec = _saved_record()
    if rec is not None:
        try:
            salt = rec["salt"]
            expected = rec["hash"]
            iterations = int(rec["iterations"])
            if len(salt) < 16 or len(expected) < 32 or iterations < 1000:
                return False
            actual = _hash_password(password, salt, iterations)
            return hmac.compare_digest(actual, expected)
        except (ValueError, TypeError):
            return False
    env = env_password()
    if env:
        # Compare fixed-length digests so the length of the env password
        # does not leak through timing.
        return hmac.compare_digest(
            hashlib.sha256(password.encode("utf-8")).digest(),
            hashlib.sha256(env.encode("utf-8")).digest(),
        )
    return False


def _validate_new_password(new_password):
    if not isinstance(new_password, str) or not new_password:
        raise ValueError("New password is required.")
    if len(new_password) < MIN_PASSWORD_LEN:
        raise ValueError(f"New password must be at least {MIN_PASSWORD_LEN} characters.")
    if len(new_password) > MAX_PASSWORD_LEN:
        raise ValueError(f"New password must be at most {MAX_PASSWORD_LEN} characters.")
    if new_password != new_password.strip():
        raise ValueError("New password cannot start or end with spaces.")
    if not any(ch.isalpha() for ch in new_password) or not any(ch.isdigit() for ch in new_password):
        raise ValueError("New password must include both letters and numbers.")
    if new_password.lower() in ("password123", "admin12345", "1234567890", "qwerty12345"):
        raise ValueError("That password is too common. Choose something unique.")


def _new_epoch():
    """Bump the session epoch (inside _LOCK) so existing admin sessions expire."""
    state = _load()
    epoch = int(state.get("session_epoch", 0) or 0) + 1
    state["session_epoch"] = epoch
    state["updated_at"] = _utc_now()
    _save(state)
    return epoch


def bump_session_epoch():
    """Sign out every admin session (including the caller unless it adopts the epoch)."""
    with _LOCK:
        return _new_epoch()


def set_password(current_password, new_password):
    """Replace the admin password with a PBKDF2 hash stored in ADMIN_AUTH_FILE.

    Returns the new session epoch (all other admin sessions are logged out).
    """
    if panel_locked() or not verify_password(current_password):
        raise PermissionError("Current password is incorrect.")
    _validate_new_password(new_password)
    if verify_password(new_password) and source() == "panel":
        raise ValueError("New password must be different from the current password.")
    salt = secrets.token_hex(16)
    iterations = PBKDF2_ITERATIONS
    digest = _hash_password(new_password, salt, iterations)
    with _LOCK:
        state = _load()
        state["password"] = {
            "algo": "pbkdf2_sha256",
            "iterations": iterations,
            "salt": salt,
            "hash": digest,
        }
        _save(state)
        epoch = _new_epoch()
    logger.info("Admin password updated from the Admin panel")
    return epoch


def reset_to_env(current_password):
    """Forget the panel-saved password and fall back to ADMIN_PASSWORD again."""
    if panel_locked() or not verify_password(current_password):
        raise PermissionError("Current password is incorrect.")
    if not env_password():
        raise ValueError("No ADMIN_PASSWORD is configured on the server to reset to.")
    with _LOCK:
        state = _load()
        state.pop("password", None)
        _save(state)
        epoch = _new_epoch()
    logger.info("Admin password reset to the server ADMIN_PASSWORD")
    return epoch
