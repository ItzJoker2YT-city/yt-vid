# halmblog_client — Halmblog.com Ghana Music API client

Python `requests` client for the calls captured from Halmblog.com's Ghana Music
browsing session (reverse-engineered with `reverse-api-engineer`, run
`fac2526f173c`): paginated category listings, song pages with JSON-LD
`MusicRecording` metadata and the direct MP3 URL, optional play-counter POST,
and MP3 header checks / downloads.

## Discovered endpoints

| Endpoint | Purpose | Response |
| --- | --- | --- |
| `GET /category/listen/ghana-music/` | Category listing, page 1 (~20 song cards + pager) | `text/html` |
| `GET /category/listen/ghana-music/page/{n}/` | Category listing, page `n` (up to ~658) | `text/html` |
| `GET /listen/{slug}/` | Song page: JSON-LD `MusicRecording`, exact `datePublished`, direct `.mp3` link | `text/html` |
| `GET /wp-content/uploads/YYYY/MM/{file}.mp3` | Direct MP3 stream (`audio/mpeg`, supports `Range` / `HEAD`) | `audio/mpeg` |
| `POST /wp-admin/admin-ajax.php` | Play counter: `action=hllc_play`, `id=<post_id>` | `204` |
| `GET /wp-json/wp/v2/posts?per_page=1` | WordPress REST API — returns `401 rest_not_logged_in` (needs a logged-in WP account) | `application/json` |

Listing cards (`a.hlh-story`) give title, artist (from `"Title by Artist"`),
page URL, lazy-loaded thumbnail and relative publish text (`"3 hours ago"`).
The grid also embeds Entertainment News promotions; `parse_listing_page(...,
music_only=True)` (the default) drops cards that are not Ghana Music songs.
Song pages give the authoritative `datePublished`, `MusicRecording`
title/artist/image and the MP3 download anchor.

## Authentication

Halmblog is behind Cloudflare and uses the `cf_clearance` cookie plus analytics
cookies (no Bearer token / API key). All values live in a session env file with
prefixed names:

- `HALMBLOG_CF_CLEARANCE`
- `HALMBLOG_GA_COOKIE`
- `HALMBLOG_GA_SESSION_COOKIE`
- `HALMBLOG_ABN_COOKIE`
- `HALMBLOG_USER_AGENT` (must match the browser that solved the challenge)
- `HALMBLOG_CDP_URL` (optional Chrome DevTools Protocol endpoint)

`cf_clearance` is bound to the User-Agent / IP and expires. On a Cloudflare
challenge (403/503) the client drops stale cookies and tries, in order:
`httpcloak` (if installed), Playwright via CDP, then headless Playwright
Chromium. Fresh cookies are written back to the session env file. In the app the
session env is `data/halmblog_session.env` (override with `HALMBLOG_ENV_FILE`);
`HALMBLOG_CF_CLEARANCE` is optional while Cloudflare lets plain `requests`
through — the User-Agent alone is enough then.

## Usage (inside the app)

`halmblog.py` wraps this package; use its functions:

```python
import halmblog

songs = halmblog.scrape_listing(1)             # list of cache-shaped dicts
detail = halmblog.scrape_song_page(songs[0]["page_url"])
print(detail["mp3_url"], detail["publish_date"])
```

Standalone:

```python
from halmblog_client import HalmblogClient

client = HalmblogClient(env_path="data/halmblog_session.env")
song = client.get_song("https://www.halmblog.com/listen/enam-yayra/")
print(song.title, song.artist, song.publish_date, song.mp3_url)
client.head_mp3(song.mp3_url)
```

## Files

- `client.py` — `HalmblogClient`: listing pages, song pages, MP3 check/download, play counter
- `parsers.py` — pure listing / song HTML + JSON-LD parsers (`Song`)
- `media.py` — MP3 `HEAD` check and streaming download
- `config.py` — constants and session env loading / cookie persistence
- `reauth.py` — Cloudflare clearance renewal ladder

## Caveats

- `publish_date` on a listing card is relative text; call `get_song()` for the
  exact ISO-8601 `datePublished`.
- Some MP3 filenames contain en-dashes; `requests` URL-encodes them
  (`%E2%80%93`).
- `httpcloak` / `playwright` are optional and only needed if Cloudflare starts
  challenging plain `requests` calls from your network.
