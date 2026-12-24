"""Pure HTML/JSON-LD parsers for Halmblog listing and song pages."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from html import unescape
from typing import Any

CARD_RE = re.compile(
    r'<a class="hlh-story[^"]*"\s+href="([^"]+)">(.*?)</a>', re.S
)
PAGER_NEXT_RE = re.compile(
    r'<a class="next page-numbers"\s+href="([^"]+)"'
)
MP3_HREF_RE = re.compile(r'(?:href|src|data-(?:mp3|audio|url))="([^"]+\.mp3(?:\?[^"]*)?)"', re.I)
LD_JSON_RE = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)
META_RE = re.compile(r'<meta\s+([^>]+)>', re.I)


@dataclass
class Song:
    """One Ghana Music entry and its resolved download metadata."""

    title: str
    artist: str
    page_url: str
    thumbnail: str | None = None
    publish_date: str | None = None
    published_text: str | None = None
    mp3_url: str | None = None
    category: str | None = None
    post_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _attr(tag: str, name: str) -> str | None:
    match = re.search(rf'\b{name}="([^"]*)"', tag, re.I)
    return unescape(match.group(1)) if match else None


def _meta_content(html: str, key: str, attr: str = "property") -> str | None:
    for tag in META_RE.findall(html):
        if _attr(tag, attr) == key:
            return _attr(tag, "content")
    return None


def split_headline(headline: str) -> tuple[str, str]:
    """Split 'Title by Artist' into (title, artist)."""
    text = unescape(headline).strip()
    if " by " in text:
        title, artist = text.rsplit(" by ", 1)
        return title.strip(), artist.strip()
    return text, ""


def _card_image(block: str) -> str | None:
    lazy = re.search(r'data-lazy-src="([^"]+)"', block)
    if lazy:
        return unescape(lazy.group(1))
    noscript = re.search(r"<noscript>\s*<img[^>]+src=\"([^\"]+)\"", block, re.S)
    if noscript and not noscript.group(1).startswith("data:"):
        return unescape(noscript.group(1))
    for img in re.findall(r"<img[^>]+>", block):
        src = _attr(img, "src")
        if src and not src.startswith("data:"):
            return src
    return None


def parse_listing_page(html: str, music_only: bool = True) -> list[Song]:
    """Extract song cards from a category listing HTML page.

    The category grid also embeds 'Entertainment News' promotions; those are
    excluded by default because they are not songs and have no artist.
    """
    songs: list[Song] = []
    for href, block in CARD_RE.findall(html):
        title_tag = re.search(r'<b class="hlh-t">(.*?)</b>', block, re.S)
        if not title_tag:
            continue
        cat = re.search(r'<span class="hlh-cat">(.*?)</span>', block, re.S)
        category = unescape(cat.group(1)).strip() if cat else None
        title, artist = split_headline(title_tag.group(1))
        if music_only and (not category or "music" not in category.lower() or not artist):
            continue
        foot = re.search(r'<span class="hlh-foot"><small>(.*?)</small>', block, re.S)
        songs.append(
            Song(
                title=title,
                artist=artist,
                page_url=unescape(href),
                thumbnail=_card_image(block),
                published_text=unescape(re.sub(r"<[^>]+>", "", foot.group(1))).strip() if foot else None,
                category=category,
            )
        )
    return songs


def has_next_page(html: str) -> bool:
    return PAGER_NEXT_RE.search(html) is not None


def _json_ld_objects(html: str) -> list[Any]:
    objects: list[Any] = []
    for raw in LD_JSON_RE.findall(html):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        graph = data.get("@graph", [data]) if isinstance(data, dict) else data
        if isinstance(graph, list):
            objects.extend(graph)
    return objects


def parse_song_page(html: str, page_url: str) -> Song:
    """Extract authoritative song fields and direct MP3 link from a song page."""
    ld = _json_ld_objects(html)
    music = next((o for o in ld if isinstance(o, dict) and o.get("@type") == "MusicRecording"), {})
    post = next((o for o in ld if isinstance(o, dict) and o.get("@type") == "BlogPosting"), {})
    artist_obj = music.get("byArtist") or {}
    artist = artist_obj.get("name") if isinstance(artist_obj, dict) else str(artist_obj)
    headline = post.get("headline") or _meta_content(html, "og:title", "name")
    title = music.get("name") or (split_headline(headline)[0] if headline else "")
    if not artist and headline:
        _, artist = split_headline(headline)

    mp3_match = MP3_HREF_RE.search(html)
    post_id_match = re.search(r"\bpostid-(\d+)\b", html)
    return Song(
        title=unescape(str(title)).strip(),
        artist=unescape(str(artist or "")).strip(),
        page_url=music.get("url") or page_url,
        thumbnail=music.get("image") or _meta_content(html, "og:image", "property"),
        publish_date=music.get("datePublished") or post.get("datePublished")
        or _meta_content(html, "article:published_time"),
        mp3_url=unescape(mp3_match.group(1)) if mp3_match else None,
        category=music.get("genre"),
        post_id=post_id_match.group(1) if post_id_match else None,
    )
