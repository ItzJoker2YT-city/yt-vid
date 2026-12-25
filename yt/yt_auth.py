"""YouTube account connection — cookie jar handling for the Admin panel.

Google does not allow signing in to an embedded third-party login, so the
site admin connects one YouTube (alt) account like this:

  1. signs in to youtube.com in their own browser,
  2. exports the youtube.com cookies (Netscape cookies.txt, JSON export, or a
     raw Cookie header) with a browser extension,
  3. pastes / uploads them in the password-protected Admin panel (/admin).

The cookies are stored server-side (private Netscape jar, chmod 600) and
engine.py uses that jar for every YouTube download, search and probe — for
all visitors of the site.

This module:
  * parses the accepted formats and keeps only YouTube/Google cookies,
  * writes the private Netscape cookie file,
  * keeps non-secret connection metadata + a small audit trail,
  * never exposes cookie values through any status function.
"""
import json
import logging
import os
import re
import threading
from datetime import datetime, timezone

import config

logger = logging.getLogger(__name__)

MAX_RAW_BYTES = 512 * 1024   # exported cookie files are a few KB at most
MAX_COOKIES = 400
MAX_EVENTS = 25

# Domains worth keeping. Everything else in an export is dropped.
_ALLOWED_DOMAINS = ("youtube.com", "google.com", "googlevideo.com", "ytimg.com")

# Cookies that only exist on a signed-in YouTube session.
_SIGNIN_COOKIES = (
    "__Secure-1PSID", "__Secure-3PSID",
    "__Secure-1PAPISID", "__Secure-3PAPISID",
    "LOGIN_INFO", "SID", "SAPISID",
)

_LOCK = threading.RLock()


# ─── Paths / helpers ─────────────────────────────────────────────────────────

def cookie_file_path():
    return getattr(
        config, "YT_AUTH_COOKIE_FILE",
        os.path.join(config.BASE_DIR, "data", "yt_cookies.txt"),
    )


def state_file_path():
    return getattr(
        config, "YT_AUTH_STATE_FILE",
        os.path.join(config.BASE_DIR, "data", "yt_auth_state.json"),
    )


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch_now():
    return int(datetime.now(timezone.utc).timestamp())


def _chmod_private(path):
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _domain_allowed(domain):
    d = (domain or "").strip().lower().lstrip(".")
    if not d:
        return False
    return any(d == allowed or d.endswith("." + allowed) for allowed in _ALLOWED_DOMAINS)


def _to_epoch(value):
    try:
        n = int(float(value))
        return n if n > 0 else 0
    except (TypeError, ValueError):
        return 0


def _iso_from_epoch(epoch):
    try:
        return datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError):
        return None


# ─── Parsers ─────────────────────────────────────────────────────────────────

def _parse_netscape(text):
    """Parse Netscape cookies.txt lines (tabs, optional #HttpOnly_ prefix)."""
    cookies = []
    for raw in text.splitlines():
        line = raw.strip("\r")
        if not line.strip():
            continue
        httponly = False
        if line.startswith("#HttpOnly_"):
            httponly = True
            line = line[len("#HttpOnly_"):]
        elif line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain = parts[0].strip()
        name = parts[5].strip()
        value = "\t".join(parts[6:])
        if not name or not _domain_allowed(domain):
            continue
        cookies.append({
            "domain": domain,
            "include_sub": parts[1].strip().upper() == "TRUE",
            "path": parts[2].strip() or "/",
            "secure": parts[3].strip().upper() == "TRUE",
            "expires": _to_epoch(parts[4]),
            "name": name,
            "value": value,
            "httponly": httponly,
        })
    return cookies


def _parse_json(text):
    """Parse a JSON cookie export (Cookie-Editor / EditThisCookie style)."""
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = data.get("cookies", [])
    if not isinstance(data, list):
        return []
    cookies = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        value = item.get("value")
        domain = str(item.get("domain") or "youtube.com").strip()
        if not name or value is None or not _domain_allowed(domain):
            continue
        host_only = bool(item.get("hostOnly"))
        cookies.append({
            "domain": domain,
            "include_sub": bool(item.get("includeSubdomains", not host_only)),
            "path": str(item.get("path") or "/"),
            "secure": bool(item.get("secure", True)),
            "expires": _to_epoch(item.get("expirationDate", item.get("expires", 0))),
            "name": name,
            "value": str(value),
            "httponly": bool(item.get("httpOnly", False)),
        })
    return cookies


def _parse_header(text):
    """Parse a raw `Cookie: a=b; c=d` header string."""
    cookies = []
    for chunk in text.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        name = name.strip()
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+", name):
            continue
        cookies.append({
            "domain": ".youtube.com",
            "include_sub": True,
            "path": "/",
            "secure": True,
            "expires": 0,
            "name": name,
            "value": value.strip(),
            "httponly": True,
        })
    return cookies


def parse_cookies(raw):
    """Accept a Netscape cookies.txt, JSON export or Cookie header.

    Returns a deduplicated list of cookie dicts (only YouTube/Google domains).
    Raises ValueError when the payload is too large.
    """
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    text = (raw or "").strip()
    if not text:
        return []
    if len(text.encode("utf-8", errors="ignore")) > MAX_RAW_BYTES:
        raise ValueError("Cookies are too large (max 512 KB). Export only youtube.com cookies.")

    cookies = []
    if text[0] in "[{":
        cookies = _parse_json(text)
    if not cookies:
        cookies = _parse_netscape(text)
    if not cookies and "=" in text and "\t" not in text:
        header = re.sub(r"^\s*cookie\s*:\s*", "", text, flags=re.I)
        cookies = _parse_header(header)

    dedup = {}
    for c in cookies:
        dedup[(c["domain"].lower(), c["path"], c["name"])] = c
    # Keep sign-in cookies first so the cap never drops them.
    ordered = sorted(dedup.values(), key=lambda c: c["name"] not in _SIGNIN_COOKIES)
    return ordered[:MAX_COOKIES]


def _format_netscape(cookies):
    lines = [
        "# Netscape HTTP Cookie File",
        "# Written by YT Studio's Admin panel (YouTube account connection).",
        "# Treat this file like a password — it can act as the connected account.",
        "",
    ]
    for c in cookies:
        domain = c["domain"]
        if c.get("httponly") and not domain.startswith("#HttpOnly_"):
            domain = "#HttpOnly_" + domain
        lines.append("\t".join([
            domain,
            "TRUE" if c.get("include_sub") else "FALSE",
            c.get("path") or "/",
            "TRUE" if c.get("secure") else "FALSE",
            str(int(c.get("expires") or 0)),
            c["name"],
            str(c.get("value", "")),
        ]))
    return "\n".join(lines) + "\n"


def read_cookies():
    """Cookie dicts currently stored in the managed jar (empty if none)."""
    path = cookie_file_path()
    try:
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            return []
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return _parse_netscape(f.read())
    except OSError:
        return []


# ─── State file ──────────────────────────────────────────────────────────────

def _load_state():
    path = state_file_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(state):
    path = state_file_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    _chmod_private(tmp)
    os.replace(tmp, path)


def _add_event(state, kind, message, ok=None):
    events = state.get("events")
    if not isinstance(events, list):
        events = []
    entry = {"at": utc_now(), "kind": kind, "message": str(message or "")[:200]}
    if ok is not None:
        entry["ok"] = bool(ok)
    events.append(entry)
    state["events"] = events[-MAX_EVENTS:]


# ─── Public API ──────────────────────────────────────────────────────────────

def status():
    """Full connection status for the Admin panel (never cookie values)."""
    state = _load_state()
    records = read_cookies()
    names = {c["name"] for c in records}
    now = _epoch_now()
    auth_records = [c for c in records if c["name"] in _SIGNIN_COOKIES]
    valid_auth = [c for c in auth_records if c["expires"] == 0 or c["expires"] > now]
    signed_in = bool(valid_auth)
    auth_expiry = [c["expires"] for c in auth_records if c["expires"] > 0]
    soonest = min(auth_expiry) if auth_expiry else 0
    events = state.get("events") if isinstance(state.get("events"), list) else []
    return {
        "connected": bool(records),
        "signed_in_cookies": signed_in,
        "cookies_expired": bool(auth_records) and not signed_in,
        "cookie_count": len(records),
        "expires_at": _iso_from_epoch(soonest) if soonest else None,
        "account_label": str(state.get("account_label") or ""),
        "source": str(state.get("source") or ""),
        "connected_at": state.get("connected_at"),
        "updated_at": state.get("updated_at"),
        "last_verified_at": state.get("last_verified_at"),
        "last_verification": state.get("last_verification") or None,
        "events": events[-MAX_EVENTS:],
    }


def public_status():
    """Small visitor-facing status (safe for the main UI pill)."""
    st = status()
    ver = st.get("last_verification") or {}
    return {
        "connected": st["connected"],
        "signed_in": st["signed_in_cookies"],
        "account_label": st["account_label"],
        "last_verified_ok": ver.get("ok") if ver else None,
        "updated_at": st["updated_at"],
    }


def save_cookies(raw, label="", source="paste"):
    """Validate, store and report on a fresh set of exported cookies."""
    cookies = parse_cookies(raw)
    if not cookies:
        raise ValueError(
            "No YouTube cookies found in that input. Export cookies for youtube.com "
            "(Netscape cookies.txt, JSON export or a Cookie header) and try again."
        )
    names = {c["name"] for c in cookies}
    signed_in = any(n in names for n in _SIGNIN_COOKIES)

    with _LOCK:
        path = cookie_file_path()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        payload = _format_netscape(cookies)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(payload)
        _chmod_private(tmp)
        os.replace(tmp, path)
        _chmod_private(path)

        now = utc_now()
        state = _load_state()
        first_connect = not state.get("connected")
        state.update({
            "connected": True,
            "cookie_count": len(cookies),
            "signed_in_cookies": signed_in,
            "source": str(source or "paste")[:20],
            "account_label": str(label or "").strip()[:60],
            "connected_at": now if first_connect else (state.get("connected_at") or now),
            "updated_at": now,
            "last_verified_at": None,
            "last_verification": None,
        })
        _add_event(state, "connected",
                   f"Cookies saved ({len(cookies)} cookies, "
                   f"{'signed-in' if signed_in else 'no sign-in cookies'} found)", ok=True)
        _save_state(state)
    logger.info("YouTube cookies saved (%d cookies, signed_in=%s, source=%s)",
                len(cookies), signed_in, source)
    return status()


def record_verification(result):
    """Persist the outcome of a live yt-dlp probe (called from engine)."""
    with _LOCK:
        state = _load_state()
        if not state.get("connected") and not os.path.isfile(cookie_file_path()):
            return
        ok = bool(result.get("ok"))
        message = str(result.get("message") or "")[:240]
        state["last_verified_at"] = utc_now()
        state["last_verification"] = {
            "ok": ok,
            "message": message,
            "video_title": str(result.get("video_title") or "")[:120],
        }
        _add_event(state, "verified", message or ("Verification passed" if ok else "Verification failed"), ok=ok)
        _save_state(state)


def clear():
    """Forget the connected account and delete the stored cookie jar."""
    with _LOCK:
        for path in (cookie_file_path(), state_file_path()):
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError as e:
                logger.warning("Could not remove %s: %s", path, e)
        state = {"connected": False}
        _add_event(state, "disconnected", "Connected account removed and cookie jar deleted")
        _save_state(state)
    logger.info("YouTube account disconnected (cookie jar cleared)")
    return status()
