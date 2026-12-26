# 🎵 YT-MP3 — YouTube to MP3 Downloader

A fast, self-hosted downloader for DJs and music lovers. Download YouTube audio (MP3, 128–320 kbps) and video (MP4, up to 1080p) from a clean web UI, plus a **live Ghana Music feed** scraped from Halmblog.com with auto-updates and an archive deep-cache.

```
✅ Works out of the box on a fresh VPS — no paid services, no API keys.
```

---

## Requirements (VPS)

| Requirement | Why | Install |
|---|---|---|
| **ffmpeg** | MP3 conversion, trimming, merged video. **Without it, MP3 downloads fail** (`ffprobe and ffmpeg not found`) | `sudo apt install -y ffmpeg` |
| Python **3.10+** (3.11+ recommended) | App runtime; yt-dlp warns on 3.10 | `sudo apt install -y python3-venv python3-pip` |
| Rust toolchain *(optional)* | Only for the public API gateway (`api-rs/`, Axum) | `curl https://sh.rustup.rs -sSf \| sh` |
| Nginx (optional) | Reverse proxy for HTTPS / domain | `sudo apt install -y nginx` |
| ~1 GB RAM, ~2 GB disk | Downloads + cache | — |

> 💡 Everything below already installs ffmpeg for you — it's only listed here so you know why it matters.

---

## Deploy on your VPS

**First, get the code onto the VPS** — the app lives in the `yt/` folder of the repo:

```bash
git clone https://github.com/ItzJoker2YT-city/yt-vid.git
cd yt-vid/yt        # ← the Flask app root
```

You now have 3 options, all proven. **Option 1 is the quickest.**

---

### Option 1 — One-command installer (RECOMMENDED, bare metal)

Works on Ubuntu 20.04+, Debian 11+, CentOS/AlmaLinux 8+. Installs ffmpeg + nginx + systemd service + firewall and health-checks the app:

```bash
cd yt-vid/yt
sudo ./scripts/install.sh
```

That's it. After it finishes:

```bash
systemctl status yt-mp3           # running?
journalctl -u yt-mp3 -f           # live logs
curl http://your-vps-ip           # web UI (via nginx on port 80)
```

What it sets up:
- App at `/opt/yt-mp3` (running as the `yt-mp3` user, waitress WSGI server)
- `.env` with production defaults (`HOST=0.0.0.0`, `PORT=5000`, `PROXY_FIX=1`, …)
- systemd service `yt-mp3` with `Restart=always`
- Nginx reverse proxy on port 80 → `127.0.0.1:5000`
- UFW firewall (HTTP + SSH)
- Downloads saved to `/music/YT-Downloads`

---

### Option 2 — Manual systemd setup

If you prefer to do it by hand (or the installer's distro isn't yours):

```bash
# 1. Dependencies (ffmpeg is the important one)
sudo apt update && sudo apt install -y python3-venv python3-pip ffmpeg nginx curl git

# 2. User + directories
sudo useradd -r -s /bin/false -d /opt/yt-mp3 yt-mp3
sudo mkdir -p /opt/yt-mp3 /music/YT-Downloads
sudo chown yt-mp3:yt-mp3 /opt/yt-mp3 /music/YT-Downloads

# 3. Copy the app (from the yt/ folder of your clone)
cd yt-vid/yt
sudo tar --exclude='.git' --exclude='data/app.log' -cf - . | sudo tar -C /opt/yt-mp3 -xf -
sudo chown -R yt-mp3:yt-mp3 /opt/yt-mp3

# 4. Python venv + deps
sudo -u yt-mp3 python3 -m venv /opt/yt-mp3/venv
sudo -u yt-mp3 /opt/yt-mp3/venv/bin/pip install -r /opt/yt-mp3/requirements.txt

# 5. Config
sudo tee /opt/yt-mp3/.env > /dev/null <<'EOF'
HOST=0.0.0.0
PORT=5000
DEBUG=False
LOG_LEVEL=INFO
DOWNLOAD_DIR=/music/YT-Downloads
DEFAULT_QUALITY=320
MAX_CONCURRENT=3
PROXY_FIX=1
EOF

# 6. systemd service
sudo tee /etc/systemd/system/yt-mp3.service > /dev/null <<'EOF'
[Unit]
Description=YT-MP3 Downloader
After=network.target

[Service]
Type=simple
User=yt-mp3
Group=yt-mp3
WorkingDirectory=/opt/yt-mp3
EnvironmentFile=/opt/yt-mp3/.env
ExecStart=/opt/yt-mp3/venv/bin/waitress-serve --host=0.0.0.0 --port=5000 --threads=8 app:app
Restart=always
RestartSec=3
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now yt-mp3

# 7. (Optional) Nginx on port 80
sudo tee /etc/nginx/sites-available/yt-mp3 > /dev/null <<'EOF'
server {
    listen 80;
    server_name _;
    client_max_body_size 50m;
    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
    }
}
EOF
sudo ln -sf /etc/nginx/sites-available/yt-mp3 /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl restart nginx

# 8. (Optional) Firewall
sudo ufw allow 'Nginx Full'
sudo ufw allow OpenSSH
sudo ufw --force enable
```

---

### Option 3 — Docker Compose

The repo ships a production `Dockerfile` (Python 3.11 + **ffmpeg** + waitress) and `docker-compose.yml` with persistent volumes:

```bash
cd yt-vid/yt
sudo docker compose up -d --build
```

- Web UI: `http://your-vps-ip:5000` (change `PORT` in the shell env to use a different host port)
- Downloads + cache persist across restarts in the `yt-downloads` / `yt-data` volumes
- Optional Nginx/Cloudflare Tunnel in front of port 5000

---

### Add SSL (strongly recommended)

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d yourdomain.com
```

Or skip nginx entirely and use a **Cloudflare Tunnel** pointing to `http://127.0.0.1:5000` — keep `PROXY_FIX=1` either way (the app already handles proxy headers).

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `HOST` | `127.0.0.1` | Bind address — use `0.0.0.0` on a VPS |
| `PORT` | `5000` | Listen port |
| `DEBUG` | `False` | `True` = Flask dev auto-reload (never in prod) |
| `DOWNLOAD_DIR` | `~/Music/YT-Downloads` | Where finished MP3/MP4 files are saved |
| `DEFAULT_QUALITY` | `320` | Default audio kbps (`128` / `192` / `320`) |
| `MAX_CONCURRENT` | `3` | Max simultaneous downloads |
| `LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |
| `PROXY_FIX` | *(empty)* | Set to `1` when running behind Nginx/Cloudflare |
| `MAX_QUEUE_SIZE` | `60` | Global cap on queued/active downloads (HTTP 429 when full) |
| `HALMBLOG_ENV_FILE` | `data/halmblog_session.env` | Session env for the reverse-engineered Halmblog client (`HALMBLOG_USER_AGENT`, optional `cf_clearance` cookies) |
| `GHANA_SEARCH_WORKERS` | `16` | Parallel listing workers for archive super-search |
| `DISABLE_BACKGROUND_JOBS` | *(empty)* | Set to `1` to skip cache warm-up / background crawlers (tests, CLI) |
| `WAITRESS_THREADS` | `8` | Worker threads for the built-in Waitress server |
| `ADMIN_PASSWORD` | _(falls back to `SITE_PASSWORD`)_ | Initial `/admin` password; the panel can save its own PBKDF2 password hash in `data/admin_auth.json` (the env value stays as fallback/reset) |
| `API_INTERNAL_TOKEN` | _(empty)_ | Shared secret between Flask and the Rust gateway. Empty = public API disabled (503) |
| `PUBLIC_API_UPSTREAM` | `http://127.0.0.1:8090` | Loopback address of the Rust gateway that Flask proxies `/api/v1/*` to |
| `SITE_SETTINGS_FILE` / `ADMIN_AUTH_FILE` / `ADMIN_ACTIVITY_FILE` / `API_KEYS_FILE` / `API_USAGE_FILE` | `data/<name>.json` | Optional runtime-state path overrides (all gitignored, chmod 600) |

---

## 🇬🇭 How the Ghana Music feed works

No setup needed — it's fully automatic:

1. **On first start** the app scrapes the Halmblog.com Ghana Music listing in the background and builds a local SQLite cache (`data/ghana_music.db`). The feed may be empty until this first build finishes.
2. **Auto-update (live)** — every ~30–60 s the app re-checks page 1 and pins any newly posted songs to the top of the feed (the "auto-updating live" dot).
3. **Deep cache** — the **"➕ Load More Pages (Deep Cache)"** button crawls deeper into the archive in the background and grows the cache page-by-page (progress shown live, resume position persisted as `max_page`).
4. **Search and MP3 links** — search uses the cached archive for fast results. A background filler rotates through song pages to attach direct `.mp3` URLs over time. For songs without a link, **Find MP3** checks the source page; it reports when no direct file is available rather than silently falling back to YouTube.

> 🛡️ The scraper is hardened for Halmblog.com's bot protection (browser-like headers, no `Accept-Encoding: br`, automatic retry fallback) — scraping works from cloud/VPS IPs just like it does locally.
>
> 🔌 **Reverse-engineered API client (`halmblog_client/`)**: the primary path uses the requests client generated with `reverse-api-engineer` from a real Halmblog browsing session. It parses the current `a.hlh-story` listing cards and the JSON-LD `MusicRecording` blocks on song pages (exact `datePublished`, `post_id`, category, MP3 URL), with per-thread connection pooling, retry/backoff and Cloudflare clearance renewal. If the client is blocked or the site changes, `halmblog.py` automatically falls back to the resilient HTML/reader-proxy/Wayback path described above — so both parsing and fetching have two independent layers.
>
> | Endpoint | Purpose |
> |---|---|
> | `GET /category/listen/ghana-music/` and `/page/{n}/` | Paginated listing (`a.hlh-story` cards; news promos filtered out) |
> | `GET /listen/{slug}/` | Song page: JSON-LD `MusicRecording` + direct `.mp3` anchor |
> | `GET /wp-content/uploads/YYYY/MM/{file}.mp3` | Direct MP3 stream (`audio/mpeg`, supports `Range`/`HEAD`) |
> | `POST /wp-admin/admin-ajax.php` | Play counter (`action=hllc_play`, `id=<post_id>`) |
>
> Auth is a Cloudflare `cf_clearance` cookie + matching User-Agent (no API key). Session values live in `data/halmblog_session.env` (see `.env.example`); `halmblog_client/reauth.py` renews clearance automatically via httpcloak → Playwright CDP → headless Chromium when available.

### Quality-of-life & public-server features

- **Queue**: bounded global worker pool (`MAX_CONCURRENT`), retry button for failed items, inline audio preview (`/api/stream/<id>` with HTTP Range), pause/resume for queued/downloading/converting tasks, per-visitor queues, ZIP dedupe, partial-file cleanup.
- **History**: per-visitor, searchable (`?q=`), single-entry delete (`/api/history/delete`), correct re-download routing (Halmblog direct MP3 vs YouTube), thumbnails, type/quality labels. Files are never exposed by path.
- **Security**: SSRF guards on URL fields (Halmblog-only for Ghana endpoints, private-IP block for YouTube URLs), Halmblog session env, output dir locked to `DOWNLOAD_DIR`, JSON error handlers, security headers, gzip, optional `SITE_PASSWORD` + `SITE_OPEN_PATHS`.
- **Ghana Music UI**: live client-side filter with match highlighting, sort (latest/title/artist), audio preview button, remembered tab/page state (`#hash` routing), 30s auto-refresh, deep-cache progress, page-size selector.
- **PWA**: `manifest.webmanifest`, `icon.svg`, service worker (`/sw.js`) caching the app shell (API/downloads always go to the network).
- **Ops**: `/api/health` (version, uptime, queue, cache songs, disk free), `PATCH /api/settings` (runtime default quality), tests in `tests/` (`python -m unittest discover -s tests -v`).

---

## Updating

```bash
# Bare metal
cd yt-vid/yt && git pull
sudo rsync -a --exclude='data/' --exclude='venv/' --exclude='.env' ./ /opt/yt-mp3/
sudo systemctl restart yt-mp3

# Docker
cd yt-vid/yt && git pull && sudo docker compose up -d --build
```

## Backup

The only state worth backing up (everything else is reproducible):

```bash
/opt/yt-mp3/data/          # download history + Ghana cache
/music/YT-Downloads/       # finished downloads
```

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `ERROR: Postprocessing: ffprobe and ffmpeg not found` | `sudo apt install -y ffmpeg`, then `sudo systemctl restart yt-mp3` |
| `Sign in to confirm you're not a bot` on every YouTube download | Your server's IP is bot-flagged by YouTube (common on datacenter/VPS IPs). Drop a logged-in `cookies.txt` in the app folder — see [YouTube bot-check fix](#youtube-bot-check-fix) |
| App won't start / port busy | `sudo systemctl status yt-mp3` and `journalctl -u yt-mp3 -f`; change `PORT` in `.env` |
| Ghana feed empty on a fresh install | It self-builds in ~1–2 min — hit **🔄 Refresh**. If it stays empty, the VPS can't reach `halmblog.com` (firewall/egress) |
| Server not responding after install | `curl http://localhost:5000/api/settings` on the VPS; check `systemctl status yt-mp3` |
| Downloads run out of disk | Point `DOWNLOAD_DIR` at a bigger volume |

---

## YouTube bot-check fix

YouTube bot-checks datacenter/VPS IPs, so downloads may fail with
`Sign in to confirm you're not a bot`. PO-token providers alone do **not** clear
this (verified) — the reliable fix is a logged-in session via cookies.

> **Why cookies keep dying:** Google invalidates a logged-in session the moment
> it sees it used from a flagged datacenter IP (session-hijacking protection).
> So cookies work for a while, then "expire". The **permanent** fix is the proxy
> below — a clean/residential IP means Google never flags the session in the
> first place.

### Option 1 — Proxy rotation (permanent fix, recommended)

Route all YouTube traffic through clean/residential IPs. Cookies then stay
valid indefinitely because the requests come from a trusted IP.

Set the `YTDLP_PROXY` env var (comma-separated list) and restart the app:

```bash
# HTTP/S proxies (most providers) — comma-separated, tried in order:
export YTDLP_PROXY="http://user:password@proxy1.example.com:8080,http://proxy2.example.com:3128"
# SOCKS5 proxies also work:
export YTDLP_PROXY="socks5://user:password@proxy.example.com:1080"
sudo systemctl restart yt-mp3
```

The engine **round-robins** across the list and **fails over** to the next proxy
whenever a route is bot-flagged, unreachable, or drops the connection — so a
couple of flaky free proxies won't take the app down. The proxy applies to every
yt-dlp call (search, probe, album scan, download). Leave it empty to connect
directly.

### Option 2 — Cookies via the Admin panel (shared alt account)

1. Open **`/admin`** on the site (linked from the Studio header / footer) and log in
   with `ADMIN_PASSWORD`.
2. Follow the 4 steps on the page: sign in to youtube.com in a private window
   with a **throwaway (alt) YouTube account**, install a cookie-export extension
   ("Get cookies.txt LOCALLY" or Cookie-Editor), export the cookies for
   youtube.com, and paste or drop the `cookies.txt` / JSON export into the panel.
3. Click **Save cookies & connect**. The page verifies the connection live with
   YouTube and shows the result.

That one connected account is used for **every visitor's** YouTube download,
playlist, search, URL probe and metadata check. The jar is stored server-side in
`data/yt_cookies.txt` (chmod 600, gitignored), cookies rotated by YouTube during
downloads are merged back automatically, and **Disconnect** deletes it immediately
— no restart needed. Without a connected account, the engine falls back to
`YTDLP_COOKIES_FILE` (`yt/cookies.txt`) if present, then anonymous requests.

> Note: the datacenter-IP bot block cannot be beaten from the server's own IP forever —
> cookies and PO tokens only work until Google re-flags the account. Only the
> proxy (or moving the app to a residential connection) makes this permanent.

---

## Admin workspace (`/admin`)

The admin panel is password-protected (never publicly exposed) and organized into 8 tabs. Version 2.2.0.

| Tab | What it does |
|---|---|
| **Overview** | Stat cards (YouTube account, active queue, library songs, API requests today, uptime, disk free), quick actions, system status (Rust gateway, API keys, token, cookie jar, maintenance, banners, proxy routes, background jobs, password source) and recent admin activity. |
| **Connected** | Existing shared YouTube cookie flow: upload/paste `cookies.txt` or JSON, verify, disconnect, live status. One alt account powers every visitor's YouTube search/download/probe. |
| **API** | Create/edit/revoke/delete public API keys (raw key shown **once**), per-key limits, one-time key reveal, endpoint reference, curl examples, and live Rust gateway status. |
| **Custom** | Site name, tagline, default format (Audio MP3 / Video MP4) and default audio quality, homepage announcement banner (type, title, text, enabled), availability note (title, text, enabled, admin link), maintenance mode (title, text, enabled), reset to defaults. Applied immediately. |
| **Queue** | Every visitor's tasks in one place (summary chips, 5 s auto-refresh): cancel active/queued tasks, remove tasks, clear finished. |
| **Library** | Ghana Music cache stats (songs, cached rows, deepest page, archive pages, storage, backend) and background jobs: refresh, deep cache, MP3 filler — with live progress polling. |
| **Logs** | Tail app / stdout / stderr logs plus the admin activity trail (lines selector, refresh, copy, clear activity). `yts_live_…` API keys are masked in output. |
| **Security** | Change admin password (PBKDF2-SHA256, 600k iterations, saved to `data/admin_auth.json`), reset to the `ADMIN_PASSWORD` env value, sign out other sessions (session epoch bump), diagnostics. |

Runtime state written by the panel (all `chmod 600`, gitignored, never in the repo):

- `data/site_settings.json` — Custom tab settings (cached by mtime, defaults when absent).
- `data/admin_auth.json` — PBKDF2 password hash + session epoch (env `ADMIN_PASSWORD` remains fallback).
- `data/admin_activity.json` — last 120 admin actions (no secrets).
- `data/api_keys.json` — API key metadata + SHA-256 hashes (raw keys are never stored).
- `data/api_usage.json` — per-key counters written by the Rust gateway.

Site customization applies to the homepage template and runtime: default format/quality are pre-selected, the announcement banner and availability note render from settings, and maintenance mode returns HTTP 503 for downloads, search and artist/album lookups while showing a maintenance banner on the homepage.

---

## Public API (Rust gateway)

External apps can send requests with an API key created in **Admin → API**. The public surface is a **Rust (Axum) gateway** in `api-rs/` (`ytvid-api`) listening on loopback (`127.0.0.1:8090`). Flask proxies `/api/v1/*` to it; the gateway is the only component that authenticates API keys and enforces rate limits, then forwards allowed calls to Flask's loopback-only `/api/_internal/v1/*` endpoints with a shared `X-Internal-Token`. Neither the internal endpoints nor `/api/admin/*` are reachable without the right credentials.

### Build & run

```bash
# On the VPS (needs the Rust toolchain; first build takes a few minutes)
cd api-rs
cargo build --release          # → target/release/ytvid-api

# Run (manually or under supervisor/systemd) — must share API_INTERNAL_TOKEN with Flask
API_BIND=127.0.0.1:8090 \
YT_DATA_DIR=/root/yt-vid/yt/data \
FLASK_UPSTREAM=http://127.0.0.1:5000 \
API_INTERNAL_TOKEN=<same random secret as Flask> \
PUBLIC_API_URL=https://ytb.runhost.bond \
./target/release/ytvid-api
```

Example supervisor program (`/etc/supervisor/conf.d/ytvid-api.conf`):

```ini
[program:ytvid-api]
command=/root/yt-vid/api-rs/target/release/ytvid-api
directory=/root/yt-vid/api-rs
environment=API_BIND="127.0.0.1:8090",YT_DATA_DIR="/root/yt-vid/yt/data",FLASK_UPSTREAM="http://127.0.0.1:5000",API_INTERNAL_TOKEN="<secret>",PUBLIC_API_URL="https://ytb.runhost.bond"
autostart=true
autorestart=true
startsecs=3
stdout_logfile=/var/log/ytvid-api.out.log
stderr_logfile=/var/log/ytvid-api.err.log
stdout_logfile_maxbytes=10MB
stderr_logfile_maxbytes=10MB
```

Add `API_INTERNAL_TOKEN="<secret>"` (and optionally `PUBLIC_API_UPSTREAM="http://127.0.0.1:8090"`) to the `ytvid` program environment as well, then restart both programs. Generate a secret with `openssl rand -hex 32`.

> If `API_INTERNAL_TOKEN` is empty on either side, `/api/v1/*` (Flask) or the gateway returns `503` — the rest of the site keeps working.

### Endpoints

All routes live under `/api/v1` on the public site and require `Authorization: Bearer yts_live_…` (or `X-API-Key: yts_live_…`).

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Gateway health (no auth) |
| `GET` | `/me` | Key name, limits and current usage |
| `GET` | `/stats` | Queue, library, maintenance and rate-limit snapshot |
| `POST` | `/download` | Queue a YouTube link, or up to `max_urls` links, as MP3/MP4 |
| `GET` | `/tasks/{task_id}` | Progress/result of a task created by this key |
| `POST` | `/search` | YouTube search (`query`, `max_results` ≤ 20) |
| `POST` | `/info` | Title, duration and playlist info for a link |

```bash
export YTS_API_KEY="yts_live_…"          # shown once when created in Admin → API
BASE="https://ytb.runhost.bond/api/v1"

curl -s -H "Authorization: Bearer $YTS_API_KEY" "$BASE/me"
curl -s -X POST "$BASE/download" \
  -H "Authorization: Bearer $YTS_API_KEY" -H "Content-Type: application/json" \
  -d '{"url":"https://www.youtube.com/watch?v=dQw4w9WgXcQ","format":"audio","quality":"320"}'
curl -s -H "Authorization: Bearer $YTS_API_KEY" "$BASE/tasks/<task_id>"
curl -s -X POST "$BASE/search" \
  -H "Authorization: Bearer $YTS_API_KEY" -H "Content-Type: application/json" \
  -d '{"query":"ghana music","max_results":5}'
```

- **Keys**: `yts_live_<40 hex>`; only the SHA-256 hash and a short prefix are stored in `data/api_keys.json`. Defaults: 30 requests/min, 500/day, 5 URLs per request (all editable per key; up to 25 URLs). Max 50 keys. Revoking takes effect immediately; deleting also removes usage stats.
- **Rate limits**: every response carries `X-RateLimit-Limit-Minute`, `X-RateLimit-Remaining-Minute`, `X-RateLimit-Limit-Day`, `X-RateLimit-Remaining-Day`; over-limit returns `429` with `Retry-After`.
- **Errors**: JSON `{ "success": false, "error": "…" }` with `400` (bad JSON/validation), `401`/`403` (missing/invalid/revoked key), `404` (unknown task or task owned by another key), `429`, `503` (gateway/token/maintenance/queue full). Tasks created through the API are tagged `api:<key_id>` and only visible to that key.
- **Usage**: counted by the Rust gateway into `data/api_usage.json` (daily + total + last used), reflected in Admin → Overview/API.

---

## Project Structure

```
yt-vid/
├── api-rs/              # Rust public API gateway (ytvid-api, Axum, loopback :8090)
│   ├── src/main.rs      # API-key auth, rate limits, usage counters, forwarding
│   ├── Cargo.toml
│   └── Cargo.lock
└── yt/
    ├── app.py               # Flask routes & API
    ├── config.py            # Settings (env vars, VERSION 2.2.0)
    ├── engine.py            # Download engine (yt-dlp)
    ├── admin_routes.py      # /admin APIs, queue/library/logs/security, /api/v1 proxy, /api/_internal/v1
    ├── admin_auth.py        # PBKDF2 admin password + session epoch
    ├── admin_log.py         # Admin activity trail
    ├── api_keys.py          # API key hashing, limits, usage stats
    ├── site_settings.py     # Custom tab settings persistence
    ├── halmblog.py          # Ghana Music data layer + resilient fallbacks
    ├── halmblog_client/     # Reverse-engineered Halmblog API client (requests)
    ├── cache_db.py          # Neon Postgres / SQLite cache + per-visitor history
    ├── requirements.txt     # Python deps
    ├── tests/               # unittest suite (parsers, API, admin tabs, API gateway)
    ├── Dockerfile           # Production image (ffmpeg included)
    ├── docker-compose.yml   # Production compose
    ├── scripts/install.sh   # One-command VPS installer
    ├── static/              # CSS + JS (admin.css / admin.js = 8-tab workspace)
    ├── templates/           # HTML (admin.html, index.html)
    └── data/                # Runtime state (history, cache, cookies, settings, API keys — gitignored)
```

## Features

- ⬇️ **Download** — single URLs, batch, playlists; MP3 128–320 kbps or MP4 480p–1080p; trim start/end
- 🔍 **Search** — YouTube search, artist/album lookup, Ghana artist browser
- 🇬🇭 **Ghana Music** — periodically refreshed feed from Halmblog.com with fast archive search and deep cache
- 📥 **Queue** — pause/resume/cancel, download all as ZIP
- 📋 **History** — persistent download history with re-download

## Database (Neon Postgres)

The app stores the Ghana music cache and download history in [Neon](https://neon.tech).

1. Create a Neon project and copy the connection string (Dashboard → **Connect**, use the pooled one).
2. Set it as `DATABASE_URL`, e.g. in `.env`:
   ```
   DATABASE_URL=postgresql://user:pass@ep-xxx-pooler.region.aws.neon.tech/neondb?sslmode=require
   ```
3. Start the app. Tables (`songs`, `meta`, `history`) are created automatically, and any existing
   `data/ghana_music.db`, `data/ghana_music.json`, or `data/history.json` is imported on first run.

If `DATABASE_URL` is not set, the app falls back to local SQLite/JSON files.

## Public-server settings (environment variables)

| Variable | Default | What it does |
|---|---|---|
| `AUTO_DELETE_DOWNLOADS` | `1` in Docker | Delete every file after it's saved, and leftovers after `FILE_TTL_MINUTES` |
| `FILE_TTL_MINUTES` | `30` | How long an unsaved file is kept |
| `MAX_ACTIVE_PER_USER` | `3` | Downloads one visitor can run at once |
| `DOWNLOADS_PER_HOUR` | `30` | Downloads per visitor per hour |
| `SEARCHES_PER_10_MIN` | `40` | Searches per visitor per 10 minutes |
| `SITE_PASSWORD` | _(empty)_ | Set it to require a password for the whole site |
| `ADMIN_PASSWORD` | _(falls back to `SITE_PASSWORD`)_ | Password for the `/admin` panel (shared YouTube account). Empty = panel locked |
| `APP_SECRET_KEY` | _(random per boot)_ | Signs the admin session cookie; set a long random string so logins survive restarts |
| `SESSION_COOKIE_SECURE` | _(off)_ | Set to `1` when the admin panel is only served over HTTPS |

Admin panel API (all require an admin session, never exposed publicly):

- Auth: `POST /api/admin/login`, `POST /api/admin/logout`
- YouTube: `GET /api/admin/youtube`, `POST /api/admin/youtube/cookies`, `POST /api/admin/youtube/verify`, `POST /api/admin/youtube/disconnect`
- Workspace: `GET /api/admin/overview`, `GET|PUT /api/admin/settings`, `POST /api/admin/settings/reset`
- API keys: `GET|POST /api/admin/api-keys`, `PATCH|DELETE /api/admin/api-keys/<id>`, `POST /api/admin/api-keys/<id>/revoke`, `GET /api/admin/api-status`
- Queue: `GET /api/admin/queue`, `POST /api/admin/queue/<task_id>/<cancel|remove>`, `POST /api/admin/queue/clear-finished`
- Library: `GET /api/admin/cache`, `POST /api/admin/cache/<refresh|deep|mp3>/start`
- Logs: `GET /api/admin/logs?source=app|out|err|activity&lines=…`, `POST /api/admin/logs/activity/clear`
- Security: `GET /api/admin/security`, `POST /api/admin/password`, `POST /api/admin/password/reset-env`, `POST /api/admin/sessions/revoke`

`GET /api/youtube-status` is a public, non-sensitive summary (connected / signed-in / last verification ok).

Public API proxy: `/api/v1` and `/api/v1/<path>` (GET/POST) forward to the Rust gateway and return `503` when the gateway or token is not configured. Internal Flask endpoints under `/api/_internal/v1/*` are loopback-only and require `X-Internal-Token`.

Each visitor (by IP) gets their own download queue and history. IPs are stored only as a salted hash.
