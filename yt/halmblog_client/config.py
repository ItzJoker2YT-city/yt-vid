"""Configuration and credential loading for the Halmblog client."""

from __future__ import annotations

import os
from pathlib import Path

BASE_URL = "https://www.halmblog.com"
LISTING_URL = f"{BASE_URL}/category/listen/ghana-music/"
LISTING_PAGE_URL = f"{BASE_URL}/category/listen/ghana-music/page/{{page}}/"
SONG_URL = f"{BASE_URL}/listen/{{slug}}/"
AJAX_URL = f"{BASE_URL}/wp-admin/admin-ajax.php"
WP_JSON_POSTS_URL = f"{BASE_URL}/wp-json/wp/v2/posts"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) HeadlessChrome/140.0.0.0 Safari/537.36"
)

# Prefixed so the client never picks up another tool's credentials.
COOKIE_VARS: dict[str, str] = {
    "cf_clearance": "HALMBLOG_CF_CLEARANCE",
    "_ga": "HALMBLOG_GA_COOKIE",
    "_ga_9R9429JGZ3": "HALMBLOG_GA_SESSION_COOKIE",
    "ABN_WIN_co_25897580631": "HALMBLOG_ABN_COOKIE",
}

# Session env file (HALMBLOG_* keys) shipped with the app; override with
# config.HALMBLOG_ENV_FILE or the HALMBLOG_ENV_FILE environment variable.
ENV_PATH = Path(__file__).with_name(".env")


def load_dotenv(path: Path = ENV_PATH) -> dict[str, str]:
    """Load NAME=value lines from .env; process environment only fills unset names."""
    values: dict[str, str] = {}
    if path.is_file():
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            name, value = name.strip(), value.strip().strip("\"'")
            if name.startswith("HALMBLOG_"):
                values[name] = value
    for name in list(COOKIE_VARS.values()) + ["HALMBLOG_USER_AGENT", "HALMBLOG_CDP_URL"]:
        if name not in values and os.environ.get(name):
            values[name] = os.environ[name]
    return values


def save_cookies_to_env(cookies: dict[str, str], path: Path = ENV_PATH) -> None:
    """Persist refreshed cookie values back into .env without touching other keys."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    inverted = {var: name for name, var in COOKIE_VARS.items()}
    out: list[str] = []
    seen: set[str] = set()
    for line in lines:
        if "=" in line and not line.strip().startswith("#"):
            key = line.split("=", 1)[0].strip()
            if key in inverted and inverted[key] in cookies:
                line = f"{key}={cookies[inverted[key]]}"
            seen.add(key)
        out.append(line)
    for cookie_name, var in COOKIE_VARS.items():
        if var not in seen and cookie_name in cookies:
            out.append(f"{var}={cookies[cookie_name]}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
