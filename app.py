import asyncio
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlparse

import httpx
import yt_dlp
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from voice_studio.router import router as voice_router
from srt_voice_generator.router import router as srt_voice_router
from telegram_bot.router import router as telegram_router
from telegram_bot.config import get_telegram_config
from telegram_bot.client import TelegramClient

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(
    title="StreamVault V2 — Video Downloader & AI Voice Studio",
    description="Compliant video metadata & authorized MP4 downloader + AI Voice Studio.",
    version="2.0.0",
)

app.include_router(voice_router)
app.include_router(srt_voice_router)
app.include_router(telegram_router)


@app.on_event("startup")
async def _register_telegram_webhook_on_startup() -> None:
    cfg = get_telegram_config()
    if cfg.is_configured:
        try:
            await TelegramClient(cfg.bot_token).set_webhook(cfg.webhook_url, cfg.webhook_secret)
        except Exception:
            pass

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

FFMPEG_AVAILABLE = shutil.which("ffmpeg") is not None


class InspectRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=2048)
    authorized: bool = Field(default=False)


def detect_platform(raw_url: str) -> tuple[str, str]:
    """Validate URL and detect supported platform (youtube, facebook, tiktok)."""
    url = raw_url.strip()
    if not url:
        return "invalid", ""
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url

    try:
        parsed = urlparse(url)
    except Exception:
        return "invalid", url

    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "invalid", url

    host = parsed.netloc.lower().split(":")[0]
    if host.startswith("www."):
        host_no_www = host[4:]
    else:
        host_no_www = host

    youtube_hosts = {
        "youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
        "youtube-nocookie.com",
    }
    facebook_hosts = {
        "facebook.com",
        "m.facebook.com",
        "web.facebook.com",
        "fb.watch",
        "fb.com",
    }
    tiktok_hosts = {
        "tiktok.com",
        "m.tiktok.com",
        "vm.tiktok.com",
        "vt.tiktok.com",
    }

    if host_no_www in youtube_hosts or host_no_www.endswith(".youtube.com"):
        return "youtube", url
    if host_no_www in facebook_hosts or host_no_www.endswith(".facebook.com"):
        return "facebook", url
    if host_no_www in tiktok_hosts or host_no_www.endswith(".tiktok.com"):
        return "tiktok", url

    return "unsupported", url


def sanitize_filename(name: str, ext: str = "mp4") -> str:
    cleaned = re.sub(r'[\\/*?:"<>|\r\n]+', "", name or "video").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)[:80].strip()
    if not cleaned:
        cleaned = "video"
    return f"{cleaned}.{ext}"


def format_filesize(num_bytes: Optional[int | float]) -> Optional[str]:
    if not num_bytes or num_bytes <= 0:
        return None
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.1f} TB"


def classify_ytdlp_error(err_msg: str) -> str:
    msg = (err_msg or "").lower()
    if "drm" in msg or "widevine" in msg or "fairplay" in msg:
        return "This video is protected by DRM and cannot be downloaded."
    if any(k in msg for k in ("confirm you're not a bot", "confirm you’re not a bot", "not a bot", "captcha", "429", "too many requests")):
        return (
            "The platform temporarily restricted automated access from this server IP. "
            "Please try again later or download directly from the platform."
        )
    if any(k in msg for k in ("private", "login", "sign in to view", "authentication", "logged-in", "members-only")):
        return (
            "This video is private or requires platform authentication. "
            "We never bypass login walls or access controls."
        )
    if any(k in msg for k in ("unavailable", "removed", "deleted", "does not exist", "not found", "404")):
        return "This video is unavailable, deleted, or the link is invalid."
    if any(k in msg for k in ("geo", "country", "region")):
        return "This video is region-restricted by the publisher and cannot be accessed."
    if "unsupported url" in msg:
        return "This specific link does not point to a downloadable video."
    if any(k in msg for k in ("ffmpeg", "ffprobe", "postprocessor", "merge")):
        return "FFmpeg error while processing video/audio streams."
    if any(k in msg for k in ("timed out", "timeout", "connection", "ssl", "http error")):
        return "Download engine error: temporary network timeout. Please try again."
    return "Unable to access downloadable streams for this link. The platform may restrict automated downloads."


async def fetch_oembed_metadata(platform: str, url: str) -> dict[str, Any]:
    endpoint = None
    if platform == "youtube":
        endpoint = f"https://www.youtube.com/oembed?url={quote(url, safe='')}&format=json"
    elif platform == "tiktok":
        endpoint = f"https://www.tiktok.com/oembed?url={quote(url, safe='')}"

    if not endpoint:
        return {}

    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.get(endpoint)
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "title": data.get("title"),
                    "uploader": data.get("author_name"),
                    "thumbnail": data.get("thumbnail_url"),
                }
    except Exception:
        pass
    return {}


def build_available_formats(info: dict[str, Any]) -> list[dict[str, Any]]:
    raw_formats = info.get("formats") or []
    results: list[dict[str, Any]] = []

    # Check if any audio stream exists for merging
    audio_streams = [
        f for f in raw_formats
        if f.get("acodec") not in (None, "none")
        and f.get("vcodec") in (None, "none")
        and f.get("url")
    ]
    best_audio = None
    if audio_streams:
        m4a_audios = [a for a in audio_streams if a.get("ext") == "m4a"]
        pool = m4a_audios if m4a_audios else audio_streams
        best_audio = max(pool, key=lambda a: a.get("abr") or a.get("tbr") or 0)

    best_audio_size = (best_audio.get("filesize") or best_audio.get("filesize_approx") or 0) if best_audio else 0

    # Group by resolution height
    by_height: dict[int, dict[str, Any]] = {}

    for f in raw_formats:
        protocol = (f.get("protocol") or "").lower()
        if protocol in ("m3u8", "m3u8_native", "http_dash_segments") and not FFMPEG_AVAILABLE:
            continue
        if f.get("has_drm"):
            continue

        vcodec = f.get("vcodec")
        acodec = f.get("acodec")
        height = f.get("height")
        ext = (f.get("ext") or "").lower()

        if vcodec in (None, "none") or not height:
            continue

        is_progressive = acodec not in (None, "none")
        if not is_progressive and not (FFMPEG_AVAILABLE and best_audio):
            continue

        # Prefer progressive MP4, then H.264 MP4, then any mergeable video
        score = 0
        if is_progressive and ext == "mp4":
            score += 100
        elif ext == "mp4":
            score += 50
        if (vcodec or "").startswith("avc1") or "h264" in (vcodec or "").lower():
            score += 30
        if protocol in ("http", "https"):
            score += 10

        existing = by_height.get(height)
        if existing and existing["_score"] >= score:
            continue

        est_size = f.get("filesize") or f.get("filesize_approx")
        if not is_progressive and est_size and best_audio_size:
            est_size = est_size + best_audio_size

        if is_progressive and ext == "mp4":
            selector = str(f.get("format_id"))
            note = "Direct MP4"
        else:
            fid = f.get("format_id")
            if best_audio and best_audio.get("format_id"):
                selector = f"{fid}+{best_audio['format_id']}/bestvideo[height<={height}]+bestaudio/best[height<={height}]"
            else:
                selector = f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/best[height<={height}]"
            note = "MP4 (H.264 + AAC)" if FFMPEG_AVAILABLE else "MP4"

        quality_label = f"{height}p"
        if height >= 2160:
            quality_label = "4K (2160p)"
        elif height >= 1440:
            quality_label = "2K (1440p)"
        elif height >= 1080:
            quality_label = "Full HD (1080p)"
        elif height >= 720:
            quality_label = "HD (720p)"

        by_height[height] = {
            "_score": score,
            "height": height,
            "format_id": selector,
            "quality": quality_label,
            "ext": "mp4",
            "filesize": format_filesize(est_size),
            "fps": f.get("fps"),
            "note": note,
        }

    for h in sorted(by_height.keys(), reverse=True):
        item = by_height[h]
        item.pop("_score", None)
        results.append(item)

    # Fallback if extractor only provided a single combined format without height
    if not results:
        combined = [
            f for f in raw_formats
            if f.get("vcodec") not in (None, "none")
            and f.get("acodec") not in (None, "none")
            and not f.get("has_drm")
        ]
        if combined:
            best = combined[-1]
            results.append({
                "height": best.get("height") or 0,
                "format_id": str(best.get("format_id") or "best"),
                "quality": f"{best.get('height')}p" if best.get("height") else "Standard MP4",
                "ext": "mp4",
                "filesize": format_filesize(best.get("filesize") or best.get("filesize_approx")),
                "fps": best.get("fps"),
                "note": "Direct MP4",
            })

    return results


def extract_info_sync(url: str) -> dict[str, Any]:
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 15,
        "retries": 3,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        return ydl.extract_info(url, download=False)


def download_video_sync(url: str, format_selector: str, out_dir: str) -> tuple[Path, str]:
    out_template = str(Path(out_dir) / "%(title).80B.%(ext)s")
    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "format": format_selector or "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "outtmpl": out_template,
        "socket_timeout": 20,
        "retries": 3,
        "fragment_retries": 3,
        "format_sort": ["vcodec:h264", "acodec:m4a", "ext:mp4:m4a"],
    }
    if FFMPEG_AVAILABLE:
        ydl_opts["merge_output_format"] = "mp4"

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        title = info.get("title") or "video"

    files = [p for p in Path(out_dir).iterdir() if p.is_file()]
    if not files:
        raise RuntimeError("Download completed without producing a media file.")

    mp4_files = [p for p in files if p.suffix.lower() == ".mp4"]
    chosen = mp4_files[0] if mp4_files else files[0]
    return chosen, sanitize_filename(title, chosen.suffix.lstrip(".") or "mp4")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "ffmpeg": FFMPEG_AVAILABLE}


@app.post("/api/inspect")
async def inspect_video(payload: InspectRequest) -> dict[str, Any]:
    platform, normalized_url = detect_platform(payload.url)
    if platform == "invalid":
        raise HTTPException(status_code=400, detail="Please enter a valid http:// or https:// video URL.")
    if platform == "unsupported":
        raise HTTPException(
            status_code=400,
            detail="Unsupported link. Only YouTube, Facebook, and TikTok video URLs are supported.",
        )

    try:
        info = await asyncio.to_thread(extract_info_sync, normalized_url)
        formats = build_available_formats(info)
        if not formats:
            return {
                "platform": platform,
                "url": normalized_url,
                "title": info.get("title") or "Untitled Video",
                "thumbnail": info.get("thumbnail"),
                "uploader": info.get("uploader") or info.get("channel") or info.get("creator"),
                "duration": info.get("duration"),
                "downloadable": False,
                "reason": "No playable, non-DRM MP4 formats are available for this video.",
                "formats": [],
            }

        return {
            "platform": platform,
            "url": normalized_url,
            "title": info.get("title") or "Untitled Video",
            "thumbnail": info.get("thumbnail"),
            "uploader": info.get("uploader") or info.get("channel") or info.get("creator"),
            "duration": info.get("duration"),
            "downloadable": True,
            "reason": None,
            "formats": formats,
        }
    except yt_dlp.utils.DownloadError as exc:
        reason = classify_ytdlp_error(str(exc))
        oembed = await fetch_oembed_metadata(platform, normalized_url)
        return {
            "platform": platform,
            "url": normalized_url,
            "title": oembed.get("title") or "Video metadata restricted",
            "thumbnail": oembed.get("thumbnail"),
            "uploader": oembed.get("uploader"),
            "duration": None,
            "downloadable": False,
            "reason": reason,
            "formats": [],
        }
    except Exception:
        oembed = await fetch_oembed_metadata(platform, normalized_url)
        return {
            "platform": platform,
            "url": normalized_url,
            "title": oembed.get("title") or "Unable to inspect video",
            "thumbnail": oembed.get("thumbnail"),
            "uploader": oembed.get("uploader"),
            "duration": None,
            "downloadable": False,
            "reason": "An unexpected error occurred while inspecting this video link.",
            "formats": [],
        }


@app.get("/api/download")
async def download_video(
    url: str = Query(..., min_length=1, max_length=2048),
    format_id: str = Query(default="best"),
    authorized: bool = Query(default=False),
):
    if not authorized:
        raise HTTPException(
            status_code=403,
            detail="Authorization confirmation is required before downloading.",
        )

    platform, normalized_url = detect_platform(url)
    if platform not in ("youtube", "facebook", "tiktok"):
        raise HTTPException(status_code=400, detail="Unsupported platform URL.")

    # Basic validation on format_id to avoid arbitrary option injection
    if not re.match(r"^[a-zA-Z0-9_+/\-\[\]=<>.,:]+$", format_id):
        raise HTTPException(status_code=400, detail="Invalid format selector.")

    tmp_dir = tempfile.mkdtemp(prefix="streamvault_")
    try:
        file_path, download_name = await asyncio.to_thread(
            download_video_sync, normalized_url, format_id, tmp_dir
        )
    except yt_dlp.utils.DownloadError as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise HTTPException(status_code=422, detail=classify_ytdlp_error(str(exc)))
    except Exception as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"Download failed: {exc}")

    file_size = file_path.stat().st_size

    def iter_file():
        with open(file_path, "rb") as f:
            while chunk := f.read(1024 * 256):
                yield chunk

    encoded_name = quote(download_name)
    headers = {
        "Content-Disposition": f"attachment; filename=\"video.mp4\"; filename*=UTF-8''{encoded_name}",
        "Content-Length": str(file_size),
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
    }

    return StreamingResponse(
        iter_file(),
        media_type="video/mp4",
        headers=headers,
        background=BackgroundTask(shutil.rmtree, tmp_dir, True),
    )


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Frontend not found.")
    return FileResponse(str(index_file))
