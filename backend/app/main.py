from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import yt_dlp
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field, field_validator

load_dotenv()
APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
GRABFLOW_USERNAME = os.getenv("GRABFLOW_USERNAME", "")
GRABFLOW_PASSWORD_HASH = os.getenv("GRABFLOW_PASSWORD_HASH", "")
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "/tmp/grabflow"))
APP_ROOT = Path(__file__).resolve().parents[1]
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
jobs: Dict[str, Dict[str, Any]] = {}
cancelled_jobs = set()
request_times = defaultdict(deque)


def positive_int_setting(name: str, default: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a whole number") from exc
    if value <= 0:
        raise RuntimeError(f"{name} must be greater than zero")
    return value


MAX_DURATION_SECONDS = positive_int_setting("MAX_DURATION_SECONDS", 6 * 60 * 60)
MAX_FILE_SIZE_BYTES = positive_int_setting("MAX_FILE_SIZE_BYTES", 1024**3)
RATE_LIMIT_PER_MINUTE = positive_int_setting("RATE_LIMIT_PER_MINUTE", 30)


def parse_password_hash(encoded_hash: str) -> tuple[int, bytes, bytes] | None:
    try:
        scheme, iterations_text, salt_hex, digest_hex = encoded_hash.split("$")
        iterations = int(iterations_text)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, TypeError):
        return None
    if (
        scheme != "pbkdf2_sha256"
        or not 100_000 <= iterations <= 2_000_000
        or len(salt) != 16
        or len(expected) != 32
    ):
        return None
    return iterations, salt, expected


def password_hash_valid(password: str, encoded_hash: str) -> bool:
    parsed = parse_password_hash(encoded_hash)
    if parsed is None:
        return False
    iterations, salt, expected = parsed
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def request_authenticated(request: Request) -> bool:
    header = request.headers.get("authorization", "")
    scheme, _, credentials = header.partition(" ")
    if scheme.lower() != "basic" or not GRABFLOW_USERNAME or not GRABFLOW_PASSWORD_HASH:
        return False
    try:
        decoded = base64.b64decode(credentials, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    username, separator, password = decoded.partition(":")
    return (
        bool(separator)
        and username.isascii()
        and hmac.compare_digest(username, GRABFLOW_USERNAME)
        and password_hash_valid(password, GRABFLOW_PASSWORD_HASH)
    )


def check_media_tools() -> None:
    missing = [name for name in ("ffmpeg", "ffprobe") if not shutil.which(name)]
    if missing:
        print("GrabFlow requires ffmpeg and ffprobe. Install both, then restart:")
        print("  Windows: winget install Gyan.FFmpeg")
        print("  macOS:   brew install ffmpeg")
        print("  Linux:   sudo apt update && sudo apt install ffmpeg")
        raise SystemExit("Missing: " + ", ".join(missing))


def validate_url(raw: str) -> str:
    value = raw.strip()
    if not value or len(value) > 2048 or any(ord(char) < 32 for char in value):
        raise ValueError("Enter a valid video link.")
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(
            "Paste a complete video link beginning with http:// or https://."
        )
    if parsed.username or parsed.password:
        raise ValueError("That link cannot be reached safely.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Enter a valid video link.") from exc
    if port is not None and port not in (80, 443):
        raise ValueError("That link cannot be reached safely.")
    host = parsed.hostname.rstrip(".").lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
        raise ValueError("That link cannot be reached safely.")
    try:
        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            addresses = [
                ipaddress.ip_address(item[4][0])
                for item in socket.getaddrinfo(host, port or (443 if parsed.scheme == "https" else 80))
            ]
        if any(not ip.is_global for ip in addresses):
            raise ValueError("That link cannot be reached safely.")
    except socket.gaierror:
        # The downloader will report DNS failures itself. A successful resolution is
        # still checked above; a DNS failure must not turn ordinary URL entry into
        # a server error when DNS is temporarily unavailable.
        addresses = []
    except ValueError as exc:
        if str(exc) == "That link cannot be reached safely.":
            raise
        raise ValueError("Enter a valid video link.")
    return value


def ydl_options(extra: Optional[dict] = None) -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 25,
        "retries": 3,
        "fragment_retries": 3,
        "concurrent_fragment_downloads": 8,
        "geo_bypass": True,
        "nocheckcertificate": False,
    }
    cookies = os.getenv("COOKIES_FILE")
    proxy = os.getenv("PROXY_URL")
    if cookies and Path(cookies).is_file():
        opts["cookiefile"] = cookies
    if proxy:
        opts["proxy"] = proxy
    if extra:
        opts.update(extra)
    return opts


def human_size(size: Optional[int]) -> Optional[str]:
    if not size or size <= 0:
        return None
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return None


def estimate_size(fmt: dict, duration: Optional[float]) -> Optional[int]:
    for key in ("filesize", "filesize_approx"):
        if fmt.get(key):
            return int(fmt[key])
    rate = fmt.get("tbr") or fmt.get("vbr") or fmt.get("abr")
    if rate and duration:
        return int(float(rate) * 1000 / 8 * duration)
    return None


def quality_height(fmt: dict) -> Optional[int]:
    """Return the conventional resolution tier for landscape and portrait video."""
    width, height = fmt.get("width"), fmt.get("height")
    if not width or not height:
        return int(height) if height else None
    return int(min(width, height))


def analyze_formats(info: dict) -> dict:
    duration = info.get("duration")
    groups: Dict[int, dict] = {}
    audios = []
    seen_audio = set()
    formats = info.get("formats", [])
    best_audio_size = max(
        (
            estimate_size(fmt, duration) or 0
            for fmt in formats
            if fmt.get("acodec") not in (None, "none")
            and fmt.get("vcodec") in (None, "none")
        ),
        default=0,
    )
    for fmt in formats:
        height = quality_height(fmt)
        if fmt.get("vcodec") not in (None, "none") and height:
            key = height
            score = (
                fmt.get("vbr") or fmt.get("tbr") or 0,
                fmt.get("fps") or 0,
                bool(fmt.get("acodec") not in (None, "none")),
            )
            prev = groups.get(key)
            if not prev or score > prev["_score"]:
                codec = str(fmt.get("vcodec", "unknown"))
                width_px, height_px = fmt.get("width"), fmt.get("height")
                if codec.startswith("avc1") or (
                    width_px
                    and height_px
                    and int(width_px) * int(height_px) <= 3840 * 2160
                ):
                    codec = "H264"
                groups[key] = {
                    "height": key,
                    "label": {6480: "12K · 6480p", 4320: "8K · 4320p"}.get(
                        key, f"{key}p"
                    ),
                    "formatId": fmt.get("format_id"),
                    "fps": int(fmt.get("fps") or 0),
                    "codec": codec,
                    "container": "MP4",
                    "size": estimate_size(fmt, duration),
                    "sizeLabel": human_size(estimate_size(fmt, duration)),
                    "hdr": bool(
                        fmt.get("dynamic_range") and fmt.get("dynamic_range") != "SDR"
                    ),
                    "_has_audio": fmt.get("acodec") not in (None, "none"),
                    "_score": score,
                }
        elif fmt.get("acodec") not in (None, "none") and fmt.get("vcodec") in (
            None,
            "none",
        ):
            ext = fmt.get("ext") or "m4a"
            key = (ext, fmt.get("acodec"), fmt.get("abr"))
            if key not in seen_audio:
                seen_audio.add(key)
                audios.append(
                    {
                        "id": fmt.get("format_id"),
                        "label": "Original audio"
                        if not audios
                        else f"{ext.upper()} · {fmt.get('abr') or '?'} kbps",
                        "format": ext.upper(),
                        "codec": fmt.get("acodec", "unknown"),
                        "bitrate": fmt.get("abr"),
                        "size": estimate_size(fmt, duration),
                        "sizeLabel": human_size(estimate_size(fmt, duration)),
                    }
                )
    qualities = []
    for height in sorted(groups, reverse=True):
        item = groups[height]
        item.pop("_score", None)
        item["container"] = "MP4"
        if not item.pop("_has_audio") and best_audio_size:
            item["size"] = (item["size"] or 0) + best_audio_size
            item["sizeLabel"] = human_size(item["size"])
        qualities.append(item)
    if not audios:
        audios = [
            {
                "id": None,
                "label": "Original audio",
                "format": "Source",
                "codec": "best available",
                "bitrate": None,
                "size": None,
                "sizeLabel": "Varies",
            }
        ]
    return {
        "title": info.get("title") or "Untitled video",
        "thumbnail": info.get("thumbnail"),
        "duration": duration,
        "uploader": info.get("uploader") or info.get("channel") or "",
        "qualities": qualities,
        "audioOptions": audios,
        "isPlaylist": info.get("_type") == "playlist",
        "playlistCount": info.get("playlist_count"),
    }


class AnalyzeRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    wholePlaylist: bool = False

    @field_validator("url")
    def url_valid(cls, value: str) -> str:
        return validate_url(value)


class DownloadRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    mode: str = "video"
    height: Optional[int] = Field(default=None, ge=1, le=20000)
    formatId: Optional[str] = Field(default=None, max_length=128)
    audioFormat: str = "original"

    @field_validator("url")
    def url_valid(cls, value: str) -> str:
        return validate_url(value)

    @field_validator("mode")
    def mode_valid(cls, value: str) -> str:
        if value not in ("video", "audio"):
            raise ValueError("Choose video or audio.")
        return value

    @field_validator("formatId")
    def format_id_valid(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and not re.fullmatch(r"[\w.-]+", value):
            raise ValueError("Unsupported video format.")
        return value

    @field_validator("audioFormat")
    def audio_valid(cls, value: str) -> str:
        if value not in ("original", "mp3", "wav", "flac"):
            raise ValueError("Unsupported audio format.")
        return value


async def scheduled_ytdlp_update():
    while True:
        await asyncio.sleep(7 * 24 * 60 * 60)
        while any(
            job.get("status") in {"queued", "downloading"} for job in jobs.values()
        ):
            await asyncio.sleep(30)
        try:
            await asyncio.to_thread(
                subprocess.run,
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--no-cache-dir",
                    "--upgrade",
                    "yt-dlp",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=300,
            )
        except Exception as exc:
            print(f"Weekly yt-dlp update failed: {exc}")
            continue
        os.execv(sys.executable, [sys.executable, *sys.argv])


@asynccontextmanager
async def lifespan(_app):
    check_media_tools()
    if APP_ENV == "production" and (
        not GRABFLOW_USERNAME or parse_password_hash(GRABFLOW_PASSWORD_HASH) is None
    ):
        raise RuntimeError(
            "Production requires GRABFLOW_USERNAME and a valid GRABFLOW_PASSWORD_HASH. "
            "Generate the hash with scripts/hash_password.py."
        )
    updater = None
    if os.getenv("YT_DLP_AUTO_UPDATE", "0").lower() in {"1", "true", "yes"}:
        updater = asyncio.create_task(scheduled_ytdlp_update())
    try:
        yield
    finally:
        if updater:
            updater.cancel()


app = FastAPI(title="GrabFlow API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in os.getenv("FRONTEND_ORIGIN", "http://localhost:5173").split(",")
        if origin.strip()
    ],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type"],
)


def add_security_headers(response, request: Request):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; "
        "form-action 'self'; img-src 'self' data: https:; media-src 'self' blob:; "
        "script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; connect-src 'self'",
    )
    response.headers.setdefault("Cache-Control", "no-store" if request.url.path.startswith("/api/") else "no-cache")
    if os.getenv("APP_ENV", "development").lower() == "production":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.middleware("http")
async def configured_rate_limit(request: Request, call_next):
    if APP_ENV == "production" and request.url.path != "/api/health":
        if not request_authenticated(request):
            response = JSONResponse({"detail": "Authentication required."}, status_code=401)
            response.headers["WWW-Authenticate"] = 'Basic realm="GrabFlow", charset="UTF-8"'
            return add_security_headers(response, request)
    if request.method == "POST" and request.url.path in {"/api/analyze", "/api/download"}:
        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > 65536:
            return add_security_headers(
                JSONResponse({"detail": "Request body is too large."}, status_code=413), request
            )
        client = request.client.host if request.client else "unknown"
        now = time.monotonic()
        bucket = request_times[client]
        while bucket and now - bucket[0] >= 60:
            bucket.popleft()
        if len(bucket) >= RATE_LIMIT_PER_MINUTE:
            return add_security_headers(
                JSONResponse(
                    {"detail": "Too many requests. Wait a minute and try again."},
                    status_code=429,
                ),
                request,
            )
        bucket.append(now)
        if len(request_times) > 10_000:
            for key in list(request_times)[:2_000]:
                if not request_times[key] or now - request_times[key][-1] > 60:
                    request_times.pop(key, None)
    return add_security_headers(await call_next(request), request)


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "ffmpeg": bool(shutil.which("ffmpeg")),
        "ffprobe": bool(shutil.which("ffprobe")),
    }


@app.post("/api/analyze")
async def analyze(body: AnalyzeRequest) -> dict:
    try:

        def extract():
            options = ydl_options(
                {
                    "extract_flat": False,
                    "noplaylist": not body.wholePlaylist,
                    "playlistend": 50,
                }
            )
            with yt_dlp.YoutubeDL(options) as ydl:
                return ydl.extract_info(body.url, download=False)

        info = await asyncio.wait_for(asyncio.to_thread(extract), timeout=90)
        playlist_items = []
        if info.get("_type") == "playlist" and info.get("entries"):
            playlist_items = [
                {
                    "title": entry.get("title") or "Untitled video",
                    "thumbnail": entry.get("thumbnail"),
                    "duration": entry.get("duration"),
                }
                for entry in info["entries"]
                if entry
            ]
            first = next((e for e in info["entries"] if e), None)
            if first and not first.get("formats"):
                with yt_dlp.YoutubeDL(ydl_options()) as ydl:
                    first = await asyncio.to_thread(
                        ydl.extract_info, first.get("url") or first.get("id"), False
                    )
            if first:
                first["_type"] = "playlist"
                first["playlist_count"] = info.get("playlist_count")
                info = first
        if not info or not info.get("formats"):
            raise HTTPException(422, "No downloadable video formats were found.")
        if info.get("duration") and info["duration"] > MAX_DURATION_SECONDS:
            raise HTTPException(413, "This video is longer than the configured limit.")
        result = analyze_formats(info)
        if not result["qualities"]:
            raise HTTPException(422, "No video qualities were found for this link.")
        result["playlistItems"] = playlist_items if body.wholePlaylist else []
        return result
    except HTTPException:
        raise
    except asyncio.TimeoutError:
        raise HTTPException(
            504, "This link took too long to analyze. Please try again."
        )
    except Exception as exc:
        raise HTTPException(422, friendly_error(exc))


def friendly_error(exc: Exception) -> str:
    message = str(exc).lower()
    if "instagram" in message and any(
        phrase in message
        for phrase in ("empty media response", "login", "restricted video", "rate-limit")
    ):
        return (
            "Instagram could not provide this Reel anonymously. Check that it opens "
            "in a logged-out browser, or configure COOKIES_FILE with a valid "
            "Instagram session and try again."
        )
    if "unsupported url" in message:
        return "This link type is not supported by the current extractor. Try the direct video or reel page."
    if "403" in message or "forbidden" in message:
        return "The source rejected this stream (HTTP 403). Reanalyze and retry, choose another quality, or configure COOKIES_FILE for login-required clips."
    if "duration did not match" in message:
        return "The downloaded file did not match the source duration. Try another quality or analyze the link again."
    if (
        "ffprobe" in message
        or "no playable" in message
        or "stream is missing" in message
    ):
        return "The downloaded file was incomplete or unreadable after two attempts. Try another quality."
    if "ffmpeg" in message or "mux" in message or "remux" in message:
        return "We couldn't prepare an MP4 from those streams. Try another quality or analyze the link again."
    if any(
        word in message
        for word in ("private", "unavailable", "not available", "login required")
    ):
        return "This video is private or unavailable. Check the link and try again."
    if any(
        word in message for word in ("timed out", "network", "connection", "http error")
    ):
        return "A network issue interrupted the request. Please try again."
    return "We couldn't read this video link. Check the URL and try again."


def probe(path: Path) -> dict:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode:
        raise RuntimeError("ffprobe could not read the downloaded file")
    data = json.loads(result.stdout)
    if not any(
        s.get("codec_type") in ("audio", "video") for s in data.get("streams", [])
    ):
        raise RuntimeError("No playable audio or video stream was found")
    return data


def create_mp4(source: Path, target: Path) -> dict:
    """Write one MP4 with video and audio, preferring widely compatible codecs."""
    common = [
        "ffmpeg",
        "-y",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
        "-map_metadata",
        "0",
    ]
    source_info = probe(source)
    video = next(
        (s for s in source_info["streams"] if s.get("codec_type") == "video"), {}
    )
    audio = next(
        (s for s in source_info["streams"] if s.get("codec_type") == "audio"), {}
    )
    width, height = video.get("width", 0), video.get("height", 0)
    transcode_video = video.get("codec_name") != "h264" and width * height <= 3840 * 2160
    transcode_audio = audio.get("codec_name") != "aac"
    codecs = (
        ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
        if transcode_video
        else ["-c:v", "copy"]
    )
    codecs += (
        ["-c:a", "aac", "-b:a", "192k"]
        if transcode_audio
        else ["-c:a", "copy"]
    )
    try:
        subprocess.run(
            [*common, *codecs, "-movflags", "+faststart", str(target)],
            capture_output=True,
            timeout=900 if transcode_video or transcode_audio else 120,
            check=True,
        )
    except subprocess.CalledProcessError:
        target.unlink(missing_ok=True)
        subprocess.run(
            [
                *common,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                str(target),
            ],
            capture_output=True,
            timeout=900,
            check=True,
        )
    return probe(target)


def run_download(job_id: str, body: DownloadRequest) -> None:
    job = jobs[job_id]
    source_duration = None
    for attempt in range(2):
        try:
            if job_id in cancelled_jobs:
                return
            job.update(
                status="downloading",
                stage="Fetching" if attempt == 0 else "Retrying",
                percent=0,
                speed="",
                eta="",
            )
            with yt_dlp.YoutubeDL(ydl_options({"noplaylist": True})) as ydl:
                info = ydl.extract_info(body.url, download=False)
            source_duration = info.get("duration")
            if source_duration and source_duration > MAX_DURATION_SECONDS:
                raise RuntimeError("This video is longer than the configured limit.")
            base = (
                re.sub(r"[^\w .()-]", "", info.get("title") or "grabflow-video").strip(
                    " ."
                )[:100]
                or "grabflow-video"
            )
            if body.mode == "audio":
                fmt = "bestaudio/best"
                post = (
                    []
                    if body.audioFormat == "original"
                    else [
                        {
                            "key": "FFmpegExtractAudio",
                            "preferredcodec": body.audioFormat,
                            "preferredquality": "320"
                            if body.audioFormat == "mp3"
                            else "0",
                        }
                    ]
                )
                merge_ext = None
            else:
                height = body.height or 1080
                selected_format = next(
                    (
                        fmt
                        for fmt in info.get("formats", [])
                        if fmt.get("format_id") == body.formatId
                        and fmt.get("vcodec") not in (None, "none")
                        and quality_height(fmt) == height
                    ),
                    None,
                ) if body.formatId else None
                if body.formatId and not selected_format:
                    raise RuntimeError(
                        "The selected video quality is no longer available. Analyze the link again."
                    )
                compatible_mp4 = not body.formatId and attempt == 0 and (
                    height <= 1080
                    and any(
                        f.get("height") == height
                        and str(f.get("vcodec", "")).startswith("avc1")
                        for f in info.get("formats", [])
                    )
                    and any(
                        str(f.get("acodec", "")).startswith("mp4a")
                        for f in info.get("formats", [])
                    )
                )
                if selected_format:
                    selected_has_audio = selected_format.get("acodec") not in (
                        None,
                        "none",
                    )
                    fmt = (
                        body.formatId
                        if selected_has_audio
                        else f"{body.formatId}+bestaudio/{body.formatId}"
                    )
                    merge_ext = (
                        selected_format.get("ext") or "mp4"
                        if selected_has_audio
                        else "mkv"
                    )
                elif attempt > 0:
                    # If the preferred streams are rejected, retry with one combined
                    # source format at or below the selected quality.
                    fmt = (
                        f"best[height<={height}]/bestvideo[height<={height}]+bestaudio"
                    )
                    merge_ext = "mkv"
                elif compatible_mp4:
                    fmt = f"bestvideo[height<={height}][vcodec^=avc1]+bestaudio[acodec^=mp4a]/bestvideo[height<={height}][vcodec^=avc1]+bestaudio"
                    merge_ext = "mp4"
                else:
                    fmt = f"bestvideo[height<={height}]+bestaudio/best/best[height<={height}]"
                    merge_ext = "mkv"
                post = []
            output = DOWNLOAD_DIR / f"{job_id}.%(ext)s"

            def hook(data):
                if job_id in cancelled_jobs:
                    raise RuntimeError("Download cancelled")
                if data.get("status") == "downloading":
                    total = (
                        data.get("total_bytes") or data.get("total_bytes_estimate") or 0
                    )
                    if data.get("downloaded_bytes", 0) > MAX_FILE_SIZE_BYTES:
                        raise RuntimeError("The download exceeds the configured size limit")
                    job.update(
                        stage="Downloading",
                        percent=min(
                            round(data.get("downloaded_bytes", 0) / total * 95, 1), 95
                        )
                        if total
                        else None,
                        speed=data.get("速度")
                        or data.get("_速度")
                        or data.get("速度")
                        or (
                            f"{data['speed'] / 1024 / 1024:.1f} MB/s"
                            if data.get("speed")
                            else ""
                        ),
                        eta=f"{int(data['eta'])}s"
                        if data.get("eta") is not None
                        else "",
                    )
                elif data.get("status") == "finished":
                    job.update(stage="Merging", percent=95)

            opts = ydl_options(
                {
                    "format": fmt,
                    "outtmpl": str(output),
                    "progress_hooks": [hook],
                    "postprocessors": post,
                    "keepvideo": False,
                    "merge_output_format": merge_ext,
                    "max_filesize": MAX_FILE_SIZE_BYTES,
                }
            )
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([body.url])
            if job_id in cancelled_jobs:
                job.update(status="cancelled", stage="Cancelled")
                return
            files = [p for p in DOWNLOAD_DIR.glob(job_id + ".*") if p.is_file()]
            if not files:
                raise RuntimeError("The downloader did not produce a file")
            path = max(files, key=lambda p: p.stat().st_mtime)
            maximum = MAX_FILE_SIZE_BYTES
            if path.stat().st_size > maximum:
                raise RuntimeError(
                    "The downloaded file exceeds the configured size limit"
                )
            if body.mode == "video":
                source_path = path
                path = DOWNLOAD_DIR / f"{job_id}.final.mp4"
                details = create_mp4(source_path, path)
                if maximum and path.stat().st_size > maximum:
                    raise RuntimeError(
                        "The downloaded file exceeds the configured size limit"
                    )
                source_path.unlink(missing_ok=True)
            else:
                details = probe(path)
            job.update(stage="Verifying", percent=100)
            duration = float(details.get("format", {}).get("duration") or 0)
            if (
                source_duration
                and duration
                and abs(duration - source_duration) > max(5, source_duration * 0.03)
            ):
                raise RuntimeError("The downloaded duration did not match the source")
            if body.mode == "video" and not any(
                s.get("codec_type") == "video" for s in details["streams"]
            ):
                raise RuntimeError("Video stream is missing")
            if body.mode == "video" and not any(
                s.get("codec_type") == "audio" for s in details["streams"]
            ):
                raise RuntimeError("Audio stream is missing")
            if body.mode == "audio" and not any(
                s.get("codec_type") == "audio" for s in details["streams"]
            ):
                raise RuntimeError("Audio stream is missing")
            job.update(
                status="ready",
                stage="Ready",
                percent=100,
                path=str(path),
                filename=f"{base}.{path.suffix.lstrip('.')}",
                size=path.stat().st_size,
            )
            return
        except Exception as exc:
            for p in DOWNLOAD_DIR.glob(job_id + ".*"):
                try:
                    p.unlink()
                except OSError:
                    pass
            if job_id in cancelled_jobs:
                job.update(status="cancelled", stage="Cancelled")
                return
            if attempt == 1:
                print(
                    f"GrabFlow download failed at {job.get('stage', 'unknown')} "
                    f"({type(exc).__name__})"
                )
                job.update(
                    status="error",
                    stage="Error",
                    error=f"Download failed verification or processing: {friendly_error(exc)}",
                )


@app.post("/api/download")
async def create_download(body: DownloadRequest) -> dict:
    job_id = uuid.uuid4().hex
    jobs[job_id] = {
        "id": job_id,
        "status": "queued",
        "stage": "Fetching",
        "percent": 0,
        "speed": "",
        "eta": "",
        "created": time.time(),
    }
    threading.Thread(target=run_download, args=(job_id, body), daemon=True).start()
    return {"jobId": job_id}


@app.get("/api/progress/{job_id}")
async def progress(job_id: str, request: Request):
    if job_id not in jobs:
        raise HTTPException(404, "Download not found")

    async def events():
        while not await request.is_disconnected():
            data = {
                k: v
                for k, v in jobs.get(job_id, {}).items()
                if k not in ("path", "created")
            }
            yield f"data: {json.dumps(data)}\n\n"
            if data.get("status") in ("ready", "error", "cancelled"):
                break
            await asyncio.sleep(0.5)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/file/{job_id}")
async def download_file(job_id: str):
    job = jobs.get(job_id)
    if (
        not job
        or job.get("status") != "ready"
        or not Path(job.get("path", "")).is_file()
    ):
        raise HTTPException(404, "File is not ready")
    path = Path(job["path"])
    return FileResponse(
        path,
        filename=job["filename"],
        media_type="application/octet-stream",
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


@app.delete("/api/download/{job_id}")
async def cancel_download(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Download not found")
    job.update(status="cancelled", stage="Cancelled")
    cancelled_jobs.add(job_id)
    if job.get("path"):
        try:
            Path(job["path"]).unlink()
        except OSError:
            pass
    return {"status": "cancelled"}


if (APP_ROOT / "static").is_dir():
    app.mount(
        "/",
        StaticFiles(directory=APP_ROOT / "static", html=True),
        name="frontend",
    )
