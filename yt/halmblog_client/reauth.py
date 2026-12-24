"""Automatic Cloudflare clearance renewal when Halmblog challenges the client."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

import requests

from .config import BASE_URL, COOKIE_VARS, save_cookies_to_env

logger = logging.getLogger("halmblog.reauth")

# Serialize renewals: 80 search workers must never launch 80 browsers at once.
_RENEW_LOCK = threading.Lock()


class ReauthError(RuntimeError):
    """Raised when no available transport can obtain a fresh clearance cookie."""


def _try_httpcloak(url: str, user_agent: str) -> dict[str, str]:
    """Try httpcloak's TLS/HTTP2-fingerprint cloaked session if installed."""
    try:
        import httpcloak  # type: ignore[import-not-found]
    except ImportError:
        return {}
    try:
        factory = getattr(httpcloak, "Session", None) or getattr(httpcloak, "Client", None)
        if factory is None:
            return {}
        try:
            client = factory(user_agent=user_agent)
        except TypeError:
            client = factory()
        response = client.get(url, timeout=30)
        text = response.text if hasattr(response, "text") else ""
        if "Just a moment" in text or getattr(response, "status_code", 0) >= 400:
            return {}
        cookies = getattr(client, "cookies", None)
        return dict(cookies) if hasattr(cookies, "items") else {}
    except Exception as exc:
        logger.warning("httpcloak renewal failed: %s", exc)
        return {}


def _browser_cookies(user_agent: str, cdp_url: str | None) -> dict[str, str]:
    """Solve a Cloudflare challenge via Playwright CDP, then a headless browser."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ReauthError(
            "Cloudflare challenged the request. Install 'httpcloak' or 'playwright' "
            "(and run 'playwright install chromium') to renew the clearance cookie."
        ) from exc

    with sync_playwright() as pw:
        context: Any = None
        browser: Any = None
        try:
            if cdp_url:
                try:
                    browser = pw.chromium.connect_over_cdp(cdp_url)
                    context = browser.contexts[0] if browser.contexts else browser.new_context()
                except Exception as exc:
                    logger.warning("CDP connection to %s failed: %s", cdp_url, exc)
            if context is None:
                browser = pw.chromium.launch(headless=True)
                context = browser.new_context(user_agent=user_agent)
            page = context.new_page()
            page.goto(BASE_URL + "/", wait_until="domcontentloaded", timeout=45000)
            for _ in range(12):
                if "Just a moment" not in page.content():
                    break
                page.wait_for_timeout(1000)
            return {c["name"]: c["value"] for c in context.cookies()}
        finally:
            if browser is not None and cdp_url is None:
                browser.close()


def renew_session(
    session: requests.Session,
    user_agent: str,
    env_path: Path,
    cdp_url: str | None = None,
) -> bool:
    """Clear stale cookies, attempt the renewal ladder, and persist fresh values."""
    with _RENEW_LOCK:
        for name in COOKIE_VARS:
            session.cookies.pop(name, None)
        session.headers["User-Agent"] = user_agent
        try:
            cookies = _try_httpcloak(BASE_URL + "/", user_agent)
            if not cookies:
                cookies = _browser_cookies(user_agent, cdp_url)
        except Exception:
            logger.exception("Automatic re-authentication unavailable")
            return False
        relevant = {name: cookies[name] for name in COOKIE_VARS if name in cookies}
        if "cf_clearance" not in relevant:
            logger.warning("Renewal did not produce a cf_clearance cookie")
            return False
        for name, value in relevant.items():
            session.cookies.set(name, value, domain="www.halmblog.com", path="/")
        try:
            save_cookies_to_env(relevant, env_path)
        except OSError as exc:
            logger.warning("Could not persist renewed cookies: %s", exc)
        logger.info("Renewed %d Halmblog cookie(s)", len(relevant))
        return True
