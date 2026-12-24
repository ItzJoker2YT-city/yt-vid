"""
Halmblog.com Ghana Music client.

Reverse-engineered API client (captured with reverse-api-engineer): paginated
category listings, song pages with JSON-LD metadata and direct MP3 URLs, MP3
header checks / downloads, and the play-counter endpoint.
"""

from .client import HalmblogClient, HalmblogError
from .config import (
    AJAX_URL,
    BASE_URL,
    COOKIE_VARS,
    DEFAULT_USER_AGENT,
    ENV_PATH,
    LISTING_PAGE_URL,
    LISTING_URL,
    WP_JSON_POSTS_URL,
    load_dotenv,
    save_cookies_to_env,
)
from .media import download_mp3, head_mp3
from .parsers import Song, has_next_page, parse_listing_page, parse_song_page

__all__ = [
    "AJAX_URL",
    "BASE_URL",
    "COOKIE_VARS",
    "DEFAULT_USER_AGENT",
    "ENV_PATH",
    "LISTING_PAGE_URL",
    "LISTING_URL",
    "WP_JSON_POSTS_URL",
    "HalmblogClient",
    "HalmblogError",
    "Song",
    "download_mp3",
    "has_next_page",
    "head_mp3",
    "load_dotenv",
    "parse_listing_page",
    "parse_song_page",
    "save_cookies_to_env",
]
