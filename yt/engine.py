"""
Download engine module.
Handles all YouTube downloading, conversion, and metadata operations using yt-dlp.
"""
import os
import re
import json
import time
import uuid
import shutil
import logging
import tempfile
import threading
import contextlib
import contextvars
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests as _requests
import yt_dlp
from mutagen.mp3 import MP3
from mutagen.id3 import ID3, TIT2, TPE1, TALB, APIC

import config
import cache_db
import yt_auth

logger = logging.getLogger(__name__)


def _find_ffmpeg():
    """
    Locate the ffmpeg executable.
    Priority: system PATH → winget install dir → imageio-ffmpeg bundled binary.
    Returns the directory containing ffmpeg, or None if not found.
    """
    # 1. Already on PATH?
    if shutil.which("ffmpeg"):
        return None  # yt-dlp will find it automatically

    # 2. Common winget install location
    winget_path = os.path.join(
        os.environ.get("LOCALAPPDATA", ""),
        "Microsoft", "WinGet", "Packages"
    )
    if os.path.isdir(winget_path):
        for root, dirs, files in os.walk(winget_path):
            if "ffmpeg.exe" in files:
                return root

    # 3. imageio-ffmpeg bundled binary (pip-installed fallback)
    try:
        import imageio_ffmpeg
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        if ffmpeg_exe and os.path.exists(ffmpeg_exe):
            return os.path.dirname(ffmpeg_exe)
    except Exception:
        pass

    return None


# Resolve ffmpeg location once at import time
FFMPEG_LOCATION = _find_ffmpeg()
if FFMPEG_LOCATION:
    logger.info("ffmpeg located at: %s", FFMPEG_LOCATION)
else:
    logger.info("ffmpeg found on system PATH")


# ─── YouTube cookie jar management ───────────────────────────────────────────
# yt-dlp rewrites its cookiefile in place and MozillaCookieJar is not thread
# safe. Every yt-dlp operation therefore gets a private temp copy of the
# cookie jar; cookies rotated by a finished session are merged back into the
# master file under a lock.

def _resolve_cookie_file():
    """Cookie file to use: connected account jar first, then YTDLP_COOKIES_FILE."""
    try:
        if os.path.isfile(yt_auth.cookie_file_path()):
            return yt_auth.cookie_file_path()
    except Exception:
        pass
    configured = getattr(config, "YTDLP_COOKIES_FILE", "") or ""
    if configured and os.path.isfile(configured):
        return configured
    return None


def _parse_cookie_lines(path):
    """name -> (cookie_line, expires_epoch) for every cookie in a jar file."""
    out = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                line = raw.rstrip("\r\n")
                if not line.strip():
                    continue
                body = line[len("#HttpOnly_"):] if line.startswith("#HttpOnly_") else line
                if body.lstrip().startswith("#"):
                    continue
                parts = body.split("\t")
                if len(parts) < 7:
                    continue
                expires = 0
                try:
                    expires = int(float(parts[4]))
                except ValueError:
                    pass
                out[(parts[0].strip(), parts[2].strip() or "/", parts[5])] = (line, expires)
    except OSError:
        return {}
    return out


_COOKIE_MERGE_LOCK = threading.Lock()


def _merge_cookie_jars(master_path, temp_path):
    """Merge cookies yt-dlp refreshed in a temp jar back into the master jar.

    Only cookies that are new or whose expiry changed are taken over; temp-only
    cookies that are already expired are ignored (e.g. probe downloads).
    """
    temp = _parse_cookie_lines(temp_path)
    if not temp:
        return
    with _COOKIE_MERGE_LOCK:
        try:
            master = _parse_cookie_lines(master_path)
            if not master:
                return
            now = time.time()
            changed = False
            for key, (line, expires) in temp.items():
                if key not in master:
                    if expires and expires < now:
                        continue
                    master[key] = (line, expires)
                    changed = True
                elif master[key][1] != expires:
                    master[key] = (line, expires)
                    changed = True
            if not changed:
                return
            lines = [
                "# Netscape HTTP Cookie File",
                "# Managed by YT Studio (cookies refreshed automatically by yt-dlp).",
                "",
            ]
            for line, _exp in sorted(master.values(), key=lambda v: v[0]):
                lines.append(line)
            tmp = f"{master_path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write("\n".join(lines) + "\n")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, master_path)
        except OSError:
            try:
                os.remove(tmp)
            except (OSError, UnboundLocalError):
                pass


@contextlib.contextmanager
def _ytdl_session(opts):
    """YoutubeDL context manager with a private, write-back copy of the cookie jar."""
    master = opts.pop("cookiefile", None)
    temp_path = None
    if master:
        try:
            fd, temp_path = tempfile.mkstemp(prefix="ytcookies-", suffix=".txt")
            os.close(fd)
            shutil.copyfile(master, temp_path)
            opts["cookiefile"] = temp_path
        except OSError:
            temp_path = None
            opts["cookiefile"] = master
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            yield ydl
    finally:
        # Restore the caller's dict so the same opts can be reused for
        # another session (e.g. opts_flat in search_youtube).
        if master:
            opts["cookiefile"] = master
        else:
            opts.pop("cookiefile", None)
        if temp_path:
            try:
                _merge_cookie_jars(master, temp_path)
            finally:
                with contextlib.suppress(OSError):
                    os.remove(temp_path)


def verify_youtube_auth():
    """Make a real yt-dlp request to YouTube and report whether it works.

    Used by the Admin panel's "Verify" button and right after cookies are
    saved, so the admin immediately sees whether the connected account passes
    YouTube's bot check.
    """
    from yt_dlp.utils import DownloadError, ExtractorError

    opts = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": False,
        "extract_flat": True,
        "skip_download": True,
        "socket_timeout": 20,
        "noplaylist": True,
    }
    _apply_youtube_auth(opts, proxy=None)
    cookies_used = "cookiefile" in opts
    try:
        with _ytdl_session(opts) as ydl:
            info = ydl.extract_info("https://www.youtube.com/watch?v=jNQXAC9IVRw", download=False)
        if info and info.get("title"):
            result = {
                "ok": True,
                "message": "YouTube accepted the request — downloads can pass the sign-in check.",
                "video_title": str(info.get("title") or "")[:120],
                "used_cookies": cookies_used,
            }
        else:
            result = {
                "ok": False,
                "message": "YouTube returned no video information. Try again in a moment.",
                "used_cookies": cookies_used,
            }
    except (DownloadError, ExtractorError) as e:
        low = str(e).lower()
        ok = False
        if "sign in to confirm" in low or "not a bot" in low:
            if not cookies_used:
                msg = ("YouTube still asks for a sign-in — no account is connected, "
                       "so requests are anonymous.")
            else:
                msg = ("YouTube still asks for a sign-in. The cookies may be stale or "
                       "exported from a browser that was not signed in — sign in again "
                       "and export fresh cookies.")
        elif "cookies" in low and ("expired" in low or "invalid" in low):
            msg = "YouTube rejected the cookies as expired or invalid. Export fresh cookies."
        elif any(s in low for s in (
            "video unavailable", "video is unavailable", "private video",
            "is private", "has been removed", "not available in your country",
        )):
            ok = True
            msg = ("yt-dlp reached YouTube and extracted the probe video without a "
                   "sign-in check, though the probe itself is unavailable "
                   f"({_friendly_error(e)}).")
        else:
            msg = _friendly_error(e)
        result = {"ok": ok, "message": msg, "video_title": "", "used_cookies": cookies_used}
    except Exception as e:  # network errors, timeouts, etc.
        result = {"ok": False, "message": _friendly_error(e), "used_cookies": cookies_used}
    return _record_and_return(result)


def _record_and_return(result):
    try:
        yt_auth.record_verification(result)
    except Exception:
        pass
    return result


def _apply_youtube_auth(opts, proxy=None):
    """Inject YouTube cookies / PO-token runtime / proxy into yt-dlp opts.

    - cookiefile: unlocks bot-checked (datacenter-flagged) IPs.
    - js_runtimes: enables bgutil/yt-dlp-ejs PO-token providers for GVS/subs.
    - proxy: routes YouTube traffic through a clean/residential IP. This is the
      only thing that permanently beats YouTube's datacenter-IP bot block —
      cookies from a residential browser get invalidated the moment Google sees
      them used from a flagged IP.
    All are optional; the app still works anonymously without them.
    """
    cookies_file = _resolve_cookie_file()
    if cookies_file:
        opts["cookiefile"] = cookies_file
        logger.debug("YouTube downloads using cookies file: %s", cookies_file)

    js_runtime = config.YTDLP_JS_RUNTIME
    if js_runtime and os.path.isfile(js_runtime):
        opts["js_runtimes"] = {"deno": {"path": js_runtime}}
    elif shutil.which("deno"):
        opts["js_runtimes"] = {"deno": {}}
    elif shutil.which("node"):
        opts["js_runtimes"] = {"node": {}}

    if proxy is None:
        proxy = _next_proxy()
    if proxy:
        opts["proxy"] = proxy
        logger.info("YouTube downloads using proxy: %s", _mask_proxy(proxy))
    return opts


def _mask_proxy(proxy):
    """Hide any credentials embedded in a proxy URL when logging it."""
    try:
        return re.sub(r"(://[^:/@]+):[^@]+@", r"\1:***@", proxy)
    except Exception:
        return "(set)"


# ─── Proxy rotation ──────────────────────────────────────────────────────────
_proxy_rr_index = 0
_proxy_rr_lock = threading.Lock()


def _proxy_rotation():
    """Parse YTDLP_PROXY (comma-separated) into a list of proxy strings."""
    raw = getattr(config, "YTDLP_PROXY", "") or ""
    return [p.strip() for p in raw.split(",") if p.strip()]


def _next_proxy():
    """Round-robin pick the next proxy in the rotation (None if none set)."""
    proxies = _proxy_rotation()
    if not proxies:
        return None
    global _proxy_rr_index
    with _proxy_rr_lock:
        p = proxies[_proxy_rr_index % len(proxies)]
        _proxy_rr_index += 1
    return p

# Global registry of active downloads — keyed by download_id
active_downloads = {}
download_lock = threading.Lock()

# Bounded worker pool — honours MAX_CONCURRENT_DOWNLOADS globally
_executor = ThreadPoolExecutor(
    max_workers=config.MAX_CONCURRENT_DOWNLOADS,
    thread_name_prefix="dl",
)
_ACTIVE_STATUSES = ("queued", "downloading", "converting", "paused")
_BAD_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_TRIM_RE = re.compile(r"^(?:\d{1,2}:)?\d{1,2}:\d{2}$")

# ─── Search cache ─────────────────────────────────────────────────────────────
# Simple in-memory cache: { query_key -> {"results": [...], "ts": timestamp} }
_search_cache = {}
_SEARCH_CACHE_TTL = 300  # seconds (5 minutes)

import time as _time



# The visitor (hashed IP) making the current request. Set by app.py before each
# request; every task created during that request belongs to that visitor.
current_client = contextvars.ContextVar("current_client", default="")


class DownloadTask:
    """Represents a single download task with progress tracking."""

    def __init__(self, url, output_dir, quality, trim_start=None, trim_end=None,
                 playlist_id=None, playlist_title=None, track_index=None, track_total=None, dl_type="audio"):
        self.id = str(uuid.uuid4())[:8]
        self.client_id = current_client.get()
        self.url = url
        self.fallback_url = None   # secondary download source (e.g. Wayback URL)
        self.output_dir = output_dir
        self.quality = quality
        self.trim_start = trim_start
        self.trim_end = trim_end
        self.dl_type = dl_type
        self.artist = ""
        self.source = "youtube"    # youtube | halmblog (direct mp3)

        # Playlist grouping metadata
        self.playlist_id = playlist_id          # shared ID for all tracks in a playlist
        self.playlist_title = playlist_title    # human-readable playlist name
        self.track_index = track_index          # 1-based position in playlist
        self.track_total = track_total          # total tracks in playlist

        # State
        self.status = "queued"          # queued | downloading | converting | done | error | paused
        self.progress = 0.0
        self.speed = ""
        self.eta = ""
        self.title = ""
        self.thumbnail = ""
        self.duration = ""
        self.filesize = ""
        self.filename = ""   # basename only
        self.filepath = ""   # full absolute path (for serving)
        self.error_message = ""
        self.created_at = datetime.now().isoformat()
        self.completed_at = None

        # Internal
        self._cancel_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()  # Not paused by default
        self._started = False
        self._last_filename = ""

    def to_dict(self):
        """Serialize task state for the frontend."""
        return {
            "id": self.id,
            "url": self.url,
            "status": self.status,
            "progress": round(self.progress, 1),
            "speed": self.speed,
            "eta": self.eta,
            "title": self.title,
            "artist": getattr(self, "artist", ""),
            "thumbnail": self.thumbnail,
            "duration": self.duration,
            "filesize": self.filesize,
            "filename": self.filename,
            "has_file": bool(self.filepath and os.path.exists(self.filepath)),
            "error_message": self.error_message,
            "quality": self.quality,
            "dl_type": self.dl_type,
            "source": getattr(self, "source", "youtube"),
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            # Playlist fields
            "playlist_id": self.playlist_id,
            "playlist_title": self.playlist_title,
            "track_index": self.track_index,
            "track_total": self.track_total,
        }


# ─── Validation / filename / metadata helpers ────────────────────────────────
def validate_trim(value):
    """Return a validated trim string (mm:ss / hh:mm:ss) or None."""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    return s if _TRIM_RE.match(s) else None


def _safe_filename(name, max_len=120):
    n = _BAD_FILENAME_CHARS.sub("", name or "")
    n = re.sub(r"\s+", " ", n).strip().rstrip(".")
    if len(n) > max_len:
        n = n[:max_len].rstrip()
    return n or "audio"


def _set_meta_from_info(task, info):
    """Populate task title/thumbnail/duration from a yt-dlp info dict."""
    if not isinstance(info, dict):
        return
    if info.get("title"):
        task.title = info["title"]
    if not task.thumbnail:
        thumb = info.get("thumbnail")
        if not thumb:
            thumbs = info.get("thumbnails") or []
            if thumbs and isinstance(thumbs[-1], dict):
                thumb = thumbs[-1].get("url")
        if thumb:
            task.thumbnail = thumb
    secs = info.get("duration")
    if secs and not task.duration:
        try:
            mins, s = divmod(int(secs), 60)
            task.duration = f"{mins}:{s:02d}"
        except (TypeError, ValueError):
            pass


def _cleanup_files(base_path):
    """Remove a media file and its yt-dlp/ffmpeg leftovers."""
    if not base_path:
        return
    stem = base_path
    for ext in (".mp3", ".mp4", ".m4a", ".webm", ".mkv", ".ogg", ".opus", ".wav",
                ".webp", ".jpg", ".jpeg", ".png"):
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    for suffix in ("", ".part", ".ytdl", ".mp3", ".mp4", ".m4a", ".webm", ".mkv",
                   ".webp", ".jpg", ".jpeg", ".png", ".temp"):
        try:
            p = stem + suffix
            if os.path.isfile(p):
                os.remove(p)
        except OSError:
            pass


def _progress_hook(task):
    """Returns a yt-dlp progress hook bound to a specific DownloadTask."""

    def hook(d):
        if task._cancel_event.is_set():
            raise Exception("Download cancelled by user")

        if d.get("filename"):
            task._last_filename = d["filename"]
        if d.get("info_dict"):
            _set_meta_from_info(task, d.get("info_dict"))

        # Block while paused (metadata above is still captured)
        task._pause_event.wait()
        if task._cancel_event.is_set():
            raise Exception("Download cancelled by user")

        if d["status"] == "downloading":
            task.status = "downloading"
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes", 0)
            if total > 0:
                task.progress = (downloaded / total) * 100
            task.speed = d.get("_speed_str", "")
            task.eta = d.get("_eta_str", "")
            task.filesize = d.get("_total_bytes_str", "")

        elif d["status"] == "finished":
            task.status = "converting"
            task.progress = 100
            task.filename = d.get("filename", "")

    return hook


def _postprocessor_hook(task):
    """Keep the UI in 'converting' while ffmpeg runs."""
    def hook(d):
        name = d.get("postprocessor", "")
        if "ExtractAudio" in name or "VideoConvertor" in name:
            if d.get("status") in ("started", "finished"):
                task.status = "converting"
    return hook


def _build_ytdlp_opts(task):
    """Build yt-dlp options dict for a given download task."""
    os.makedirs(task.output_dir, exist_ok=True)

    # Sanitise title for safe filenames; playlist tracks go into a subfolder
    if task.playlist_title:
        safe_pl = _safe_filename(task.playlist_title, max_len=80)
        out_dir = os.path.join(task.output_dir, safe_pl)
    else:
        out_dir = task.output_dir
    os.makedirs(out_dir, exist_ok=True)

    outtmpl = os.path.join(out_dir, "%(title)s.%(ext)s")

    opts = {
        **config.YTDLP_BASE_OPTS,
        "outtmpl": outtmpl,
        "progress_hooks": [_progress_hook(task)],
        "postprocessor_hooks": [_postprocessor_hook(task)],
        "writethumbnail": True,
        "postprocessor_args": [],
        "noplaylist": True,   # single-video opts never pull a playlist
    }

    if task.dl_type == "video":
        if task.quality == "1080p":
            video_format = "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best"
        elif task.quality == "720p":
            video_format = "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best"
        elif task.quality == "480p":
            video_format = "bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/best[height<=480][ext=mp4]/best"
        else:
            video_format = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"

        opts["format"] = video_format
        opts["postprocessors"] = [
            {'key': 'FFmpegVideoConvertor', 'preferedformat': 'mp4'},
            {'key': 'FFmpegMetadata'},
            {'key': 'EmbedThumbnail'}
        ]
    else:
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": task.quality,
            }
        ]

    # Inject ffmpeg location if not on PATH
    if FFMPEG_LOCATION:
        opts["ffmpeg_location"] = FFMPEG_LOCATION

    # Audio trimming via ffmpeg postprocessor args
    if task.trim_start or task.trim_end:
        pp_args = []
        if task.trim_start:
            pp_args += ["-ss", task.trim_start]
        if task.trim_end:
            pp_args += ["-to", task.trim_end]
        opts["postprocessor_args"] = {"ffmpeg": pp_args}

    return _apply_youtube_auth(opts)


def _embed_metadata(filepath, info):
    """Embed ID3 metadata (title, artist, thumbnail) into the MP3 file."""
    try:
        audio = MP3(filepath, ID3=ID3)
        try:
            audio.add_tags()
        except Exception:
            pass

        tags = audio.tags
        tags.add(TIT2(encoding=3, text=info.get("title", "")))
        tags.add(TPE1(encoding=3, text=info.get("uploader", "Unknown Artist")))
        tags.add(TALB(encoding=3, text=info.get("album", "YouTube Download")))

        # Embed thumbnail if available (with correct mime type + size cap)
        base = filepath.rsplit(".", 1)[0]
        for ext, mime_type in ((".webp", "image/webp"), (".jpg", "image/jpeg"),
                               (".jpeg", "image/jpeg"), (".png", "image/png")):
            thumb_path = base + ext
            if os.path.exists(thumb_path):
                with open(thumb_path, "rb") as img:
                    data = img.read(2 * 1024 * 1024)
                tags.add(APIC(encoding=3, mime=mime_type, type=3, desc="Cover", data=data))
                try:
                    os.remove(thumb_path)
                except OSError:
                    pass
                break

        audio.save()
        logger.info("Metadata embedded for: %s", filepath)
    except Exception as e:
        logger.warning("Failed to embed metadata: %s", e)


def _embed_mp3_metadata(filepath, title, artist, thumbnail="", album="Halmblog.com"):
    """Embed ID3 metadata into an MP3 file, downloading thumbnail if it's a URL."""
    try:
        audio = MP3(filepath, ID3=ID3)
        try:
            audio.add_tags()
        except Exception:
            pass
        tags = audio.tags
        tags.add(TIT2(encoding=3, text=title))
        tags.add(TPE1(encoding=3, text=artist or "Unknown Artist"))
        tags.add(TALB(encoding=3, text=album))

        # Download thumbnail if it's a URL (size cap + content-type check)
        thumb_data = None
        mime = "image/jpeg"
        if thumbnail and thumbnail.startswith("http"):
            try:
                with _requests.get(thumbnail, timeout=10, stream=True) as r:
                    r.raise_for_status()
                    ctype = (r.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip()
                    if ctype.startswith("image/"):
                        data = r.raw.read(2 * 1024 * 1024, decode_content=True)
                        if data:
                            thumb_data, mime = data, ctype
            except Exception:
                pass
        # Fallback to local file
        if thumb_data is None:
            for ext, ext_mime in ((".webp", "image/webp"), (".jpg", "image/jpeg"), (".png", "image/png")):
                p = filepath.rsplit(".", 1)[0] + ext
                if os.path.exists(p):
                    with open(p, "rb") as f:
                        thumb_data = f.read(2 * 1024 * 1024)
                    mime = ext_mime
                    break
        if thumb_data:
            tags.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=thumb_data))
        audio.save()
        logger.info("Metadata embedded (direct): %s", filepath)
    except Exception as e:
        logger.warning("Failed to embed direct metadata: %s", e)


def _run_download(task):
    """Execute a single-video download in a background thread.

    Tries each proxy in the rotation in order, failing over when a proxy is
    bot-flagged, unreachable, or otherwise errors. Falls back to the direct
    connection (the flagged server IP) only when no proxy is configured.
    """
    if task._cancel_event.is_set():
        task.status = "error"
        task.error_message = "Cancelled by user"
        return
    task._pause_event.wait()   # paused while queued
    if task._cancel_event.is_set():
        task.status = "error"
        task.error_message = "Cancelled by user"
        return
    task._started = True
    task.status = "downloading"

    proxies = _proxy_rotation() or [None]
    for attempt, proxy in enumerate(proxies):
        try:
            _run_download_once(task, proxy)
            if task.status == "done":
                return
            # Route failed (bot-check, proxy dropped connection, etc.) — if
            # more routes remain, fail over to the next one.
            if attempt < len(proxies) - 1:
                logger.warning(
                    "Route %d failed (%s): %s; trying next route",
                    attempt,
                    _mask_proxy(proxy) if proxy else "direct",
                    (task.error_message or "")[:120],
                )
                continue
            return
        except Exception as e:
            task.status = "error"
            task.error_message = _friendly_error(e)
            logger.error("Download attempt %d failed for %s: %s", attempt, task.url, e)
            if attempt >= len(proxies) - 1:
                return

    if task.status != "done":
        task.status = "error"
        task.error_message = task.error_message or "All download routes failed"


def _run_download_once(task, proxy=None):
    """Single download attempt through one proxy route (or the direct IP)."""
    try:
        task.error_message = ""
        task.progress = 0
        opts = _build_ytdlp_opts(task)
        # Surface real yt-dlp errors (e.g. YouTube bot checks) instead of the
        # generic None return that `ignoreerrors` would produce.
        opts["ignoreerrors"] = False
        if proxy:
            opts["proxy"] = proxy
        else:
            opts.pop("proxy", None)

        with _ytdl_session(opts) as ydl:
            # One extraction performs the download and returns the metadata.
            # A separate probe doubled YouTube requests and could be blocked
            # before the actual download even started.
            info = ydl.extract_info(task.url, download=True)

            if info is None:
                raise Exception("Could not retrieve video information")

            # Populate task metadata
            task.title = info.get("title", "Unknown")
            task.thumbnail = info.get("thumbnail", "")
            duration_secs = info.get("duration", 0)
            if duration_secs:
                mins, secs = divmod(int(duration_secs), 60)
                task.duration = f"{mins}:{secs:02d}"

            # Locate the output file
            raw_filename = ydl.prepare_filename(info)
            base_name = raw_filename.rsplit(".", 1)[0]

            if task.dl_type == "video":
                expected_ext = ".mp4"
            else:
                expected_ext = ".mp3"

            expected_path = base_name + expected_ext

            # If playlist downloads were written into a subfolder, yt-dlp's base_name
            # may not line up with our filesystem layout. So we verify and (if needed)
            # do a targeted filesystem search inside that subfolder.
            playlist_dir = None
            if task.playlist_title:
                safe_pl = "".join(c for c in task.playlist_title if c not in r'\/:*?"<>|').strip()
                playlist_dir = os.path.join(task.output_dir, safe_pl)

            if not os.path.exists(expected_path):
                if playlist_dir and os.path.isdir(playlist_dir):
                    # Prefer exact filename match first
                    candidate = os.path.join(playlist_dir, os.path.basename(expected_path))
                    if os.path.exists(candidate):
                        expected_path = candidate
                    else:
                        # Then pick the newest converted file in that playlist folder
                        search_ext = expected_ext
                        newest = None
                        newest_mtime = None
                        try:
                            for name in os.listdir(playlist_dir):
                                if not name.lower().endswith(search_ext.lower()):
                                    continue
                                full = os.path.join(playlist_dir, name)
                                if not os.path.isfile(full):
                                    continue
                                mtime = os.path.getmtime(full)
                                if newest is None or mtime > newest_mtime:
                                    newest = full
                                    newest_mtime = mtime
                        except Exception:
                            newest = None

                        if newest:
                            expected_path = newest

            if not os.path.isfile(expected_path):
                raise FileNotFoundError(
                    f"Conversion did not produce the expected {expected_ext} file"
                )

            if task.dl_type == "audio":
                _embed_metadata(expected_path, info)
            task.filepath = expected_path
            task.filename = os.path.basename(expected_path)

            task.status = "done"
            task.progress = 100
            task.completed_at = datetime.now().isoformat()
            _save_history_entry(task, info, expected_path if os.path.exists(expected_path) else raw_filename)

            logger.info("Download complete: %s → %s", task.title, task.filename)

    except Exception as e:
        task.status = "error"
        task.error_message = _friendly_error(e)
        task.progress = 0
        task.speed = ""
        task.eta = ""
        _cleanup_files(task._last_filename or expected_path if "expected_path" in locals() else task._last_filename)
        logger.error("Download failed for %s: %s", task.url, e)



def _run_playlist(url, output_dir, quality, parent_cancel, parent_pause, dl_type="audio"):
    """
    Detect a playlist URL, spawn one DownloadTask per track, and run them
    sequentially so the queue shows individual per-song progress.
    Returns the list of created tasks.
    """
    probe_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",  # fast — no full download
        "ignoreerrors": True,
    }
    if FFMPEG_LOCATION:
        probe_opts["ffmpeg_location"] = FFMPEG_LOCATION
    _apply_youtube_auth(probe_opts)

    tasks = []
    try:
        with _ytdl_session(probe_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if info is None:
                return tasks

            if info.get("_type") != "playlist":
                # Not actually a playlist — fall through to normal download
                return tasks

            playlist_title = info.get("title", "Playlist")
            playlist_id = str(uuid.uuid4())[:8]
            entries = [e for e in info.get("entries", []) if e]
            total = len(entries)

            logger.info("Playlist '%s' — %d tracks detected", playlist_title, total)

            for i, entry in enumerate(entries, start=1):
                # Resolve the video URL from the flat entry
                entry_url = (
                    entry.get("webpage_url")
                    or entry.get("url")
                    or (f"https://www.youtube.com/watch?v={entry['id']}" if entry.get("id") else None)
                )
                if not entry_url:
                    continue

                # Create a dedicated task for this track
                task = DownloadTask(
                    url=entry_url,
                    output_dir=output_dir,
                    quality=quality,
                    playlist_id=playlist_id,
                    playlist_title=playlist_title,
                    track_index=i,
                    track_total=total,
                    dl_type=dl_type,
                )
                # Pre-fill title from flat info so the UI shows something immediately
                task.title = entry.get("title", f"Track {i}")

                with download_lock:
                    active_downloads[task.id] = task

                tasks.append(task)

    except Exception as e:
        logger.error("Playlist probe failed for %s: %s", url, e)
        return tasks

    # Run downloads sequentially inside one worker slot (avoids hammering YouTube).
    # Each track keeps its own pause/cancel events so pausing one song works.
    def _run_all():
        for task in tasks:
            if parent_cancel.is_set() or task._cancel_event.is_set():
                task.status = "error"
                task.error_message = "Cancelled by user"
                continue
            _run_download(task)

    _executor.submit(_run_all)
    return tasks


def _save_history_entry(task, info, filepath):
    """Record a completed download in the history table (Neon)."""
    entry = {
        "id": task.id,
        "title": info.get("title", task.title),
        "artist": info.get("uploader", "Unknown"),
        "url": task.url,
        "filename": os.path.basename(filepath),
        "filepath": filepath,
        "quality": task.quality,
        "duration": task.duration,
        "thumbnail": info.get("thumbnail", ""),
        "dl_type": task.dl_type,
        "source": "youtube",
        "downloaded_at": datetime.now().isoformat(),
    }

    cache_db.add_history_entry(entry, getattr(task, "client_id", ""))


def probe_url(url):
    """
    Quickly fetch metadata for a URL without downloading anything.
    Returns a dict with: is_playlist, title, track_count, thumbnail.
    """
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "ignoreerrors": True,
    }
    if FFMPEG_LOCATION:
        opts["ffmpeg_location"] = FFMPEG_LOCATION
    _apply_youtube_auth(opts)

    try:
        with _ytdl_session(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                return {"error": "Could not retrieve info"}

            if info.get("_type") == "playlist":
                entries = [e for e in info.get("entries", []) if e]
                return {
                    "is_playlist": True,
                    "title": info.get("title", "Playlist"),
                    "track_count": len(entries),
                    "thumbnail": (entries[0].get("thumbnails") or [{}])[-1].get("url", "")
                    if entries else "",
                }
            else:
                duration_secs = info.get("duration", 0)
                duration_str = ""
                if duration_secs:
                    mins, secs = divmod(int(duration_secs), 60)
                    duration_str = f"{mins}:{secs:02d}"
                return {
                    "is_playlist": False,
                    "title": info.get("title", "Unknown"),
                    "track_count": 1,
                    "thumbnail": info.get("thumbnail", ""),
                    "duration": duration_str,
                }
    except Exception as e:
        logger.error("probe_url failed: %s", e)
        return {"error": str(e)}


# ─── Public API ───────────────────────────────────────────────────────────────

def start_download(url, output_dir=None, quality=None, trim_start=None, trim_end=None, dl_type="audio"):
    """
    Queue a download for a URL.
    Automatically detects playlists and spawns per-track tasks.
    Returns a list of tasks (single-item list for videos, multi-item for playlists).
    """
    output_dir = output_dir or config.DEFAULT_DOWNLOAD_DIR
    quality = quality or config.DEFAULT_QUALITY

    # Heuristic: playlist URLs contain 'list=' and no 'v=' param,
    # or explicitly contain 'playlist?list='
    is_playlist = (
        "playlist?list=" in url
        or ("list=" in url and "watch?v=" not in url)
    )

    if is_playlist:
        # Shared cancel/pause events for the whole playlist
        cancel_event = threading.Event()
        pause_event = threading.Event()
        pause_event.set()
        tasks = _run_playlist(url, output_dir, quality, cancel_event, pause_event, dl_type)
        if tasks:
            return tasks  # list of per-track DownloadTask objects
        # If probe returned empty, fall through to single-video

    task = DownloadTask(url, output_dir, quality, trim_start, trim_end, dl_type=dl_type)

    with download_lock:
        active_downloads[task.id] = task

    _executor.submit(_run_download, task)

    return [task]


def start_batch_download(urls, output_dir=None, quality=None):
    """Queue multiple downloads. Returns list of task objects."""
    tasks = []
    for url in urls:
        url = url.strip()
        if url:
            task = start_download(url, output_dir, quality)
            tasks.append(task)
    return tasks


def get_task(task_id):
    """Get a download task by ID."""
    return active_downloads.get(task_id)


def get_all_tasks(client_id=None):
    """Get active download tasks (only this visitor's when client_id is given)."""
    with download_lock:
        return [t.to_dict() for t in active_downloads.values()
                if client_id is None or t.client_id == client_id]


def queue_size():
    """Number of queued/active tasks globally (used for the queue cap)."""
    with download_lock:
        return sum(1 for t in active_downloads.values() if t.status in _ACTIVE_STATUSES)


def get_client_tasks(client_id):
    """Task objects owned by one visitor."""
    with download_lock:
        return [t for t in active_downloads.values() if t.client_id == client_id]


def pause_task(task_id):
    """Pause a queued/downloading/converting download."""
    task = active_downloads.get(task_id)
    if task and task.status in ("queued", "downloading", "converting"):
        task._pause_event.clear()
        task.status = "paused"
        return True
    return False


def resume_task(task_id):
    """Resume a paused download."""
    task = active_downloads.get(task_id)
    if task and task.status == "paused":
        task._pause_event.set()
        task.status = "downloading" if task._started else "queued"
        return True
    return False


def cancel_task(task_id):
    """Cancel a download."""
    task = active_downloads.get(task_id)
    if task:
        task._cancel_event.set()
        task._pause_event.set()  # Unblock if paused
        task.status = "error"
        task.error_message = "Cancelled by user"
        _delete_task_file(task)
        return True
    return False


def _delete_task_file(task):
    """Delete a task's file from disk (public server: don't keep files)."""
    if not config.AUTO_DELETE_DOWNLOADS:
        return
    path = getattr(task, "filepath", "") or ""
    for p in (path, path + ".part") if path else ():
        try:
            if os.path.isfile(p):
                os.remove(p)
        except OSError as e:
            logger.warning("Could not delete %s: %s", p, e)
    task.filepath = ""


def remove_task(task_id):
    """Remove a completed/failed task from the active list and delete its file."""
    with download_lock:
        task = active_downloads.pop(task_id, None)
    if task:
        _delete_task_file(task)
        return True
    return False


def retry_task(task_id):
    """Re-queue a failed/finished task with its original parameters."""
    task = active_downloads.get(task_id)
    if not task:
        return None
    if getattr(task, "source", "youtube") == "halmblog":
        return start_direct_download(
            task.url, title=task.title, artist=getattr(task, "artist", ""),
            thumbnail=task.thumbnail, output_dir=task.output_dir,
            quality=task.quality, fallback_url=getattr(task, "fallback_url", "") or "",
        )
    return start_download(
        task.url, output_dir=task.output_dir, quality=task.quality,
        trim_start=task.trim_start, trim_end=task.trim_end, dl_type=task.dl_type,
    )


def shutdown():
    """Stop worker threads cleanly (called from atexit)."""
    try:
        _executor.shutdown(wait=False, cancel_futures=True)
    except Exception:
        pass


def _friendly_error(exc):
    """Map raw yt-dlp exceptions to user-friendly messages."""
    msg = str(exc).lower()
    if "cancelled" in msg or "canceled" in msg:
        return "Cancelled by user."
    if "sign in to confirm you're not a bot" in msg or "not a bot" in msg:
        try:
            connected = bool(yt_auth.status().get("connected"))
        except Exception:
            connected = False
        if connected:
            return (
                "YouTube still flags this server as a bot. The connected account's "
                "cookies may be stale — an admin can reconnect it in the Admin panel."
            )
        return (
            "YouTube is blocking this server's IP as a bot. An admin needs to connect "
            "a YouTube account in the Admin panel (YouTube account page)."
        )
    if "drm" in msg:
        return "This video is DRM protected and cannot be downloaded."
    if "members-only" in msg or "members only" in msg:
        return "Members-only video — cannot download."
    if "video unavailable" in msg or "video is unavailable" in msg or "this video is not available" in msg:
        return "Video unavailable — it may be private or deleted."
    if "copyright" in msg:
        return "Download blocked due to a copyright claim."
    if "age" in msg and ("restrict" in msg or "confirm" in msg):
        return "Age-restricted video — cannot download without login."
    if "private video" in msg or "is private" in msg:
        return "This video is private."
    if "region" in msg or "geo" in msg or "not available in your country" in msg:
        return "Video not available in your region."
    if "ffmpeg" in msg:
        return "FFmpeg error during conversion — is FFmpeg installed?"
    if "network" in msg or "timed out" in msg or "timeout" in msg:
        return "Network error — check your internet connection."
    if "not an mp3" in msg or "web page" in msg:
        return "The source returned a web page instead of an MP3."
    return "Download failed. Please try again."


def search_youtube(query, max_results=10):
    """Search YouTube and return results.

    Speed strategy:
    - extract_flat=True  -> yt-dlp reads the search-page only, skipping
                            a separate HTTP fetch for every video (~80% faster).
    - CDN thumbnail URL  -> built from video ID, no extra network hit.
    - In-memory cache    -> repeat queries return instantly (5-min TTL).
    """
    try:
        max_results = max(1, min(int(max_results), 96))
    except (TypeError, ValueError):
        max_results = 10
    cache_key = f"{query.lower().strip()}|{max_results}"
    now = _time.time()

    cached = _search_cache.get(cache_key)
    if cached and (now - cached["ts"]) < _SEARCH_CACHE_TTL:
        logger.info("Search cache hit: %s", query)
        return cached["results"]

    opts = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "extract_flat": True,   # <-- main speedup: no per-video page fetches
        "socket_timeout": 10,
    }
    _apply_youtube_auth(opts)

    search_query = f"ytsearch{max_results}:{query}"

    try:
        with _ytdl_session(opts) as ydl:
            result = ydl.extract_info(search_query, download=False)
            if not result:
                return []
            entries = result.get("entries", [])

            results = []
            for entry in entries:
                if not entry:
                    continue

                vid_id = entry.get("id", "")

                duration_secs = entry.get("duration") or 0
                if duration_secs:
                    mins, secs = divmod(int(duration_secs), 60)
                    duration_str = f"{mins}:{secs:02d}"
                else:
                    duration_str = ""

                # YouTube CDN thumbnail — always available, zero extra requests
                thumb = (f"https://i.ytimg.com/vi/{vid_id}/mqdefault.jpg"
                         if vid_id else entry.get("thumbnail", ""))

                results.append({
                    "id": vid_id,
                    "title": entry.get("title", "Unknown"),
                    "url": (entry.get("webpage_url")
                            or entry.get("url")
                            or f"https://www.youtube.com/watch?v={vid_id}"),
                    "thumbnail": thumb,
                    "duration": duration_str,
                    "channel": (entry.get("uploader")
                                or entry.get("channel")
                                or entry.get("uploader_id", "Unknown")),
                    "views": entry.get("view_count", 0),
                })

            _search_cache[cache_key] = {"results": results, "ts": now}
            logger.info("Search '%s' -> %d results", query, len(results))
            return results

    except Exception as e:
        logger.error("YouTube search failed: %s", e)
        return []


def prewarm_cache(queries, max_results=10):
    """Pre-populate the search cache for a list of queries.
    Run from a daemon thread after startup so first searches hit the cache.
    """
    for query in queries:
        cache_key = f"{query.lower().strip()}|{max_results}"
        if cache_key not in _search_cache:
            try:
                search_youtube(query, max_results)
                logger.info("Cache pre-warmed: %s", query)
                _time.sleep(1.5)   # polite delay between requests
            except Exception as e:
                logger.warning("Prewarm failed for '%s': %s", query, e)


def _find_artist_channel(artist, ydl):
    """
    Locate the artist's YouTube channel URL.
    Priority:
      1. Auto-generated "Artist - Topic" channel (most accurate for discography)
      2. Top search result's channel URL (fallback)
    Returns a channel URL string or None.
    """
    for query in [f"{artist} - Topic", f"{artist} official"]:
        try:
            info = ydl.extract_info(f"ytsearch3:{query}", download=False)
            if not info:
                continue
            for entry in (info.get("entries") or []):
                if not entry:
                    continue
                ch_url = entry.get("channel_url") or entry.get("uploader_url")
                if not ch_url:
                    continue
                # Prefer the Topic channel if we can detect it
                ch_name = (entry.get("channel") or entry.get("uploader") or "").lower()
                if "topic" in ch_name or artist.lower() in ch_name:
                    return ch_url
        except Exception as e:
            logger.warning("Channel lookup query '%s' failed: %s", query, e)
    return None


def search_artist_albums(artist, max_results=6):
    """Search YouTube for an artist's albums and playlists.

    Strategy (channel-first):
      1. Locate the artist's YouTube channel (Topic channel preferred).
      2. Pull their channel /playlists page — these are their real albums/EPs.
      3. Hard-filter out mixtapes, freestyles, compilations.
      4. If channel yields < 3 albums, fall back to keyword search.
      5. Always try to return at least 3 results.
    """
    from datetime import datetime
    year = datetime.now().year
    cache_key = f"albums|{artist.lower().strip()}|{year}"
    now = _time.time()

    cached = _search_cache.get(cache_key)
    if cached and (now - cached["ts"]) < _SEARCH_CACHE_TTL:
        logger.info("Album cache hit: %s", artist)
        return cached["results"]

    # Keywords that identify real albums/EPs
    ALBUM_KEYWORDS = {"album", "ep", "collection", "deluxe", "full album", "official album"}
    # Content that is NOT an album — hard reject these
    REJECT_KEYWORDS = {
        "mixtape", "mix tape", " mix ",      # DJ mixes / mashups
        "freestyle", "cypher",               # rap freestyles
        "remix",                             # remixed tracks
        "best of", "greatest hits",          # compilations
        "compilation", "instrumental",
        "karaoke", "cover", "reaction",
        "music video", "official video",     # video singles
        "lyric video", "lyrics video",
        "animated", "visualizer",            # visual-only content
    }

    opts_flat = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "extract_flat": True,
        "socket_timeout": 15,
    }
    _apply_youtube_auth(opts_flat)

    seen_ids = set()
    results = []

    def _is_album_entry(title, duration_secs, track_count):
        """Return True if this entry looks like a real album/EP."""
        t = title.lower()

        # Hard reject — never an album
        if any(kw in t for kw in REJECT_KEYWORDS):
            return False

        keyword_match = any(kw in t for kw in ALBUM_KEYWORDS)
        has_tracks    = bool(track_count and 5 <= track_count <= 30)
        is_long_video = bool(duration_secs and duration_secs >= 1200)  # >= 20 min

        # A short video (< 15 min) that only matched a keyword like "ep" is almost
        # certainly a music video ABOUT an EP, not the EP itself — skip it.
        if keyword_match and not has_tracks:
            if duration_secs and duration_secs < 900:
                return False

        return keyword_match or has_tracks or is_long_video


    def _build_result(entry, vid_id, artist_name):
        title = entry.get("title", "Unknown")
        duration_secs = entry.get("duration") or 0
        if duration_secs:
            m, s = divmod(int(duration_secs), 60)
            h, m2 = divmod(m, 60)
            duration_str = f"{h}h {m2}m" if h else f"{m}:{s:02d}"
        else:
            duration_str = ""
        url = (entry.get("webpage_url") or entry.get("url")
               or f"https://www.youtube.com/watch?v={vid_id}")
        thumb = (entry.get("thumbnail")
                 or f"https://i.ytimg.com/vi/{vid_id}/mqdefault.jpg")
        is_playlist = "list=" in url or "playlist" in url
        return {
            "id": vid_id,
            "title": title,
            "url": url,
            "thumbnail": thumb,
            "duration": duration_str,
            "duration_secs": duration_secs,
            "channel": (entry.get("uploader") or entry.get("channel") or artist_name),
            "is_playlist": is_playlist,
            "track_count": entry.get("playlist_count") or None,
        }

    # ── Step 1: Find the artist's YouTube channel ──────────────────────────
    channel_url = None
    try:
        with _ytdl_session(opts_flat) as ydl:
            channel_url = _find_artist_channel(artist, ydl)
    except Exception as e:
        logger.warning("Channel find failed for '%s': %s", artist, e)

    # ── Step 2: Fetch playlists directly from channel /playlists page ──────
    if channel_url:
        playlists_url = channel_url.rstrip("/") + "/playlists"
        logger.info("Fetching channel playlists: %s", playlists_url)
        try:
            with _ytdl_session({**opts_flat, "extract_flat": "in_playlist"}) as ydl:
                info = ydl.extract_info(playlists_url, download=False)
                if info:
                    for entry in (info.get("entries") or []):
                        if not entry or len(results) >= max_results:
                            break
                        pl_id = entry.get("id", "")
                        if not pl_id or pl_id in seen_ids:
                            continue
                        title = entry.get("title", "")
                        track_count = entry.get("playlist_count") or 0
                        if not _is_album_entry(title, 0, track_count):
                            continue
                        seen_ids.add(pl_id)
                        results.append(_build_result(entry, pl_id, artist))
        except Exception as e:
            logger.warning("Channel playlist fetch failed for '%s': %s", artist, e)

    # ── Step 3: Keyword fallback if channel gave < 3 albums ───────────────
    if len(results) < 3:
        fallback_queries = [
            f"{artist} full album official",
            f"{artist} album {year}",
            f"{artist} EP official",
        ]
        try:
            with _ytdl_session(opts_flat) as ydl:
                for query in fallback_queries:
                    if len(results) >= max_results:
                        break
                    info = ydl.extract_info(
                        f"ytsearch{max_results}:{query}", download=False
                    )
                    if not info:
                        continue
                    for entry in (info.get("entries") or []):
                        if not entry or len(results) >= max_results:
                            break
                        vid_id = entry.get("id", "")
                        if not vid_id or vid_id in seen_ids:
                            continue
                        title = entry.get("title", "")
                        duration_secs = entry.get("duration") or 0
                        track_count = entry.get("playlist_count") or 0
                        if not _is_album_entry(title, duration_secs, track_count):
                            continue
                        seen_ids.add(vid_id)
                        results.append(_build_result(entry, vid_id, artist))
        except Exception as e:
            logger.error("Album fallback search failed for '%s': %s", artist, e)

    _search_cache[cache_key] = {"results": results, "ts": now}
    logger.info("Album search '%s' -> %d results (channel=%s)", artist, len(results), bool(channel_url))
    return results



def get_history(client_id=""):
    """Load this visitor's download history from the database."""
    try:
        return cache_db.get_history(client_id)
    except Exception as e:  # noqa: BLE001
        logger.error("Failed to load history: %s", e)
        return []


def clear_history(client_id=""):
    """Clear this visitor's download history."""
    cache_db.clear_history(client_id)
    return True


def delete_history_entry(entry_id, client_id=""):
    """Delete one history entry belonging to this visitor."""
    return cache_db.delete_history_entry(entry_id, client_id)


# ─── Direct MP3 Download (no yt-dlp — purely HTTP) ───────────────────────────

def _save_history_entry_direct(task, filepath):
    """Record a direct-download entry in the history table (Neon)."""
    entry = {
        "id": task.id,
        "title": task.title or os.path.basename(filepath).replace("_", " ").rsplit(".", 1)[0],
        "url": task.url,
        "artist": getattr(task, "artist", "") or "Halmblog.com",
        "quality": task.quality,
        "filepath": filepath,
        "filename": os.path.basename(filepath),
        "duration": "",
        "thumbnail": task.thumbnail or "",
        "dl_type": "audio",
        "source": "halmblog",
        "downloaded_at": datetime.now().isoformat(),
    }

    cache_db.add_history_entry(entry, getattr(task, "client_id", ""))


def _stream_mp3(task, resp, out_path):
    """Stream an MP3 response to disk with progress tracking (shared by the
    primary and fallback download attempts)."""
    total = int(resp.headers.get("content-length", 0))
    if total:
        task.filesize = _format_bytes(total)

    downloaded = 0
    start_time = _time.time()
    chunk_size = 131072  # 128 KiB
    content_type = resp.headers.get("content-type", "").lower()
    if "text/html" in content_type or "application/json" in content_type:
        raise ValueError("The source returned a web page instead of an MP3")

    with open(out_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=chunk_size):
            if task._cancel_event.is_set():
                raise Exception("Cancelled by user")

            # Respect pause
            task._pause_event.wait()
            if task._cancel_event.is_set():
                raise Exception("Cancelled by user")

            if not chunk:
                continue
            if downloaded == 0 and chunk.lstrip().lower().startswith((b"<html", b"<!doctype")):
                raise ValueError("The source returned a web page instead of an MP3")

            f.write(chunk)
            downloaded += len(chunk)

            if total > 0:
                task.progress = (downloaded / total) * 100

            elapsed = _time.time() - start_time
            if elapsed > 0:
                speed = downloaded / elapsed
                task.speed = f"{_format_bytes(int(speed))}/s"

                if total > 0 and speed > 0:
                    remaining = (total - downloaded) / speed
                    task.eta = _format_seconds(int(remaining))


def _run_direct_download(task):
    """
    Download a direct MP3 URL via HTTP streaming with progress tracking.
    Integrates with the same task model the rest of the app uses.
    If the primary URL is WAF-blocked (403 etc.) and the task has a
    fallback_url (a Wayback serving URL captured with the page), retries
    from there so downloads still work from an IP-blocked server.
    """
    if task._cancel_event.is_set():
        task.status = "error"
        task.error_message = "Cancelled by user"
        return
    task._pause_event.wait()   # paused while queued
    if task._cancel_event.is_set():
        task.status = "error"
        task.error_message = "Cancelled by user"
        return
    task._started = True
    part_path = ""
    try:
        out_dir = task.output_dir
        os.makedirs(out_dir, exist_ok=True)

        # Build a safe filename: Title by Artist (+ short id to avoid collisions)
        artist = getattr(task, "artist", "")
        title = task.title or "song"
        raw_name = f"{title} by {artist}" if artist else title
        safe_name = _safe_filename(raw_name, max_len=120)
        out_path = os.path.join(out_dir, f"{safe_name}-{task.id}.mp3")
        part_path = out_path + ".part"

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            "Referer": "https://www.halmblog.com/",
        }

        task.status = "downloading"
        task.progress = 0.0

        source_url = task.url
        fallback_url = getattr(task, "fallback_url", None)

        def _fetch_to_part(url, timeout):
            with _requests.get(url, headers=headers, stream=True, timeout=timeout) as resp:
                resp.raise_for_status()
                _stream_mp3(task, resp, part_path)

        last_exc = None
        for attempt in range(1, 3):
            if task._cancel_event.is_set():
                raise Exception("Cancelled by user")
            try:
                _fetch_to_part(source_url, (10, 45))
                last_exc = None
                break
            except _requests.HTTPError as exc:
                last_exc = exc
                # 4xx/5xx on the primary: try Wayback fallback immediately
                if fallback_url and exc.response is not None and exc.response.status_code >= 400:
                    break
                if attempt < 2:
                    _time.sleep(1.5)
            except _requests.RequestException as exc:
                last_exc = exc
                if attempt < 2:
                    _time.sleep(1.5)

        if last_exc is not None:
            if fallback_url:
                logger.warning(
                    "Direct MP3 failed (%s) — retrying via Wayback fallback %s",
                    source_url, fallback_url,
                )
                if os.path.isfile(part_path):
                    os.remove(part_path)
                _fetch_to_part(fallback_url, (10, 90))
            else:
                raise last_exc

        os.replace(part_path, out_path)
        part_path = ""

        # Embed metadata into the downloaded MP3
        try:
            _embed_mp3_metadata(out_path, task.title, artist or "Unknown Artist",
                                thumbnail=task.thumbnail)
        except Exception:
            pass  # non-fatal

        task.status = "done"
        task.progress = 100
        task.filename = os.path.basename(out_path)
        task.filepath = out_path
        task.completed_at = datetime.now().isoformat()

        _save_history_entry_direct(task, out_path)
        logger.info("Direct download complete: %s → %s", task.title, task.filename)

    except Exception as e:
        for p in (part_path,):
            if p and os.path.isfile(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        task.status = "error"
        task.error_message = _friendly_error(e)
        task.progress = 0
        task.speed = ""
        task.eta = ""
        logger.error("Direct download failed for %s: %s", task.url, e)


def _format_bytes(num):
    """Return a human-readable byte string."""
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024:
            return f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} TB"


def _format_seconds(secs):
    """Return HH:MM:SS or MM:SS string."""
    if secs < 60:
        return f"00:{secs:02d}"
    mins, s = divmod(secs, 60)
    if mins < 60:
        return f"{mins:02d}:{s:02d}"
    h, m = divmod(mins, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def start_direct_download(url, title="", artist="", thumbnail="", output_dir=None, quality="320", fallback_url=""):
    """
    Queue a direct MP3 HTTP download so it appears in the queue UI with progress.
    fallback_url: optional Wayback serving URL used if the primary URL is
    WAF-blocked (e.g. halmblog.com blocking a datacenter IP).
    Returns the DownloadTask ( wrapped in a list, like start_download ).
    """
    output_dir = output_dir or config.DEFAULT_DOWNLOAD_DIR
    task = DownloadTask(url, output_dir, quality, dl_type="audio")
    task.source = "halmblog"
    task.title = title or url.split("/")[-1].rsplit(".", 1)[0].replace("-", " ").replace("_", " ")
    task.artist = artist
    task.thumbnail = thumbnail
    task.fallback_url = fallback_url or None

    with download_lock:
        active_downloads[task.id] = task

    _executor.submit(_run_direct_download, task)

    return [task]
