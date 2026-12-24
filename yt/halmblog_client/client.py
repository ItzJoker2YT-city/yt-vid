"""HTTP client replicating Halmblog.com Ghana Music calls."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import requests

from .config import (
    AJAX_URL,
    BASE_URL,
    COOKIE_VARS,
    DEFAULT_USER_AGENT,
    ENV_PATH,
    LISTING_PAGE_URL,
    LISTING_URL,
    load_dotenv,
)
from .media import download_mp3 as _download_mp3
from .media import head_mp3 as _head_mp3
from .parsers import Song, has_next_page, parse_listing_page, parse_song_page
from .reauth import renew_session

logger = logging.getLogger("halmblog.client")


class HalmblogError(RuntimeError):
    """Base error for unexpected Halmblog responses."""


class HalmblogClient:
    """Requests-based client for category listings, song pages and MP3 downloads."""

    def __init__(self, env_path: Path = ENV_PATH, timeout: float = 25.0) -> None:
        self.env_path = Path(env_path)
        self.timeout = timeout
        self.settings = load_dotenv(self.env_path)
        self.user_agent = self.settings.get("HALMBLOG_USER_AGENT", DEFAULT_USER_AGENT)
        self.cdp_url = self.settings.get("HALMBLOG_CDP_URL")
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": self.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,image/apng,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Upgrade-Insecure-Requests": "1",
            }
        )
        for cookie_name, var in COOKIE_VARS.items():
            if self.settings.get(var):
                self.session.cookies.set(
                    cookie_name, self.settings[var], domain="www.halmblog.com", path="/"
                )

    @staticmethod
    def listing_url(page: int) -> str:
        if page < 1:
            raise ValueError("page must be >= 1")
        return LISTING_URL if page == 1 else LISTING_PAGE_URL.format(page=page)

    def _request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        response = None
        for attempt in range(1, 4):
            response = self.session.request(method, url, timeout=self.timeout, **kwargs)
            challenged = (
                response.status_code in (401, 403, 503)
                or response.headers.get("cf-mitigated") == "challenge"
                or "<title>Just a moment" in response.text[:2000]
            )
            if challenged and response.status_code != 401:
                logger.warning("Challenge (%s) on %s; attempting clearance renewal", response.status_code, url)
                if renew_session(self.session, self.user_agent, self.env_path, self.cdp_url):
                    response = self.session.request(method, url, timeout=self.timeout, **kwargs)
            # Retry transient rate-limit / server errors for idempotent GETs
            if (method.upper() == "GET" and response.status_code in (429, 500, 502, 504)
                    and attempt < 3):
                wait = min(4.0, 0.8 * (2 ** (attempt - 1)))
                logger.warning("Transient HTTP %s on %s; retrying in %.1fs", response.status_code, url, wait)
                time.sleep(wait)
                continue
            break
        if response.status_code >= 400:
            raise HalmblogError(f"{method} {url} returned {response.status_code}")
        return response

    def fetch_html(self, url: str, referer: str | None = None) -> str:
        """GET any Halmblog page (listing, song, ...) and return its HTML."""
        headers = {"Referer": referer} if referer else None
        return self._request("GET", url, headers=headers).text

    def _fetch_listing_html(self, page: int) -> str:
        return self.fetch_html(self.listing_url(page))

    def get_listing_page(self, page: int = 1, music_only: bool = True) -> list[Song]:
        """GET /category/listen/ghana-music/ (or /page/N/) and parse song cards."""
        return parse_listing_page(self._fetch_listing_html(page), music_only=music_only)

    def has_next_page(self, page: int = 1) -> bool:
        """Check the pagination nav for a NEXT link."""
        return has_next_page(self._fetch_listing_html(page))

    def get_song(self, page_url: str) -> Song:
        """GET a /listen/<slug>/ page and resolve exact metadata plus MP3 URL."""
        # path: slug or /listen/<slug>/ or a full URL
        url = page_url if page_url.startswith("http") else BASE_URL + (
            page_url if page_url.startswith("/") else f"/listen/{page_url}/"
        )
        html = self.fetch_html(url, referer=LISTING_URL)
        return parse_song_page(html, url)

    def get_download_url(self, page_url: str) -> str | None:
        """Resolve the direct .mp3 download URL from a song page."""
        return self.get_song(page_url).mp3_url

    def list_songs(
        self,
        page: int = 1,
        max_pages: int = 1,
        resolve_details: bool = False,
        music_only: bool = True,
    ) -> list[Song]:
        """List songs across paginated category pages, optionally opening each song."""
        songs: list[Song] = []
        for current in range(page, page + max_pages):
            html = self._fetch_listing_html(current)
            items = parse_listing_page(html, music_only=music_only)
            if not items:
                break
            songs.extend(self.get_song(item.page_url) if resolve_details else item for item in items)
            if not has_next_page(html):
                break
        return songs

    def head_mp3(self, mp3_url: str) -> dict[str, str]:
        """HEAD a resolved MP3 URL to verify accessibility and size."""
        return _head_mp3(self.session, mp3_url, self.timeout)

    def download_mp3(self, mp3_url: str, destination: str | Path) -> Path:
        """Stream a direct MP3 URL to disk."""
        return _download_mp3(self.session, mp3_url, destination, self.timeout)

    def record_play(self, post_id: str) -> bool:
        """POST admin-ajax.php action=hllc_play&id=<post_id> (play counter)."""
        try:
            response = self.session.post(
                AJAX_URL,
                files={"action": (None, "hllc_play"), "id": (None, str(post_id))},
                headers={"Referer": "https://www.halmblog.com/"},
                timeout=self.timeout,
            )
            return response.status_code == 200 or response.status_code == 204
        except requests.RequestException as exc:
            logger.warning("Play counter failed for post %s: %s", post_id, exc)
            return False
