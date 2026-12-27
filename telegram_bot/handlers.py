"""Telegram Bot update handlers sharing the srt_voice_generator and app.py downloader backends."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from srt_voice_generator.character_assigner import FEMALE_VOICE, MALE_VOICE, assign_voices
from srt_voice_generator.job_manager import job_manager
from srt_voice_generator.srt_parser import parse_srt

from .client import TelegramClient
from .config import TelegramConfig

logger = logging.getLogger("streamvault.telegram")
SMART_ARROW_RE = re.compile(r"[–—]+>")
TELEGRAM_MAX_VIDEO_BYTES = 50 * 1024 * 1024  # 50 MB Bot API limit


@dataclass
class UserSession:
    user_id: int
    chat_id: int
    mode: str = "idle"  # idle | awaiting_video_url | awaiting_srt
    pending_subtitles: list[dict[str, Any]] = field(default_factory=list)
    speaker_map: dict[str, str] = field(default_factory=dict)
    active_job_id: str | None = None
    pending_video_url: str | None = None
    pending_formats: list[dict[str, Any]] = field(default_factory=list)
    status_text: str = "Idle"
    task: asyncio.Task | None = None
    updated_at: float = field(default_factory=time.time)


class TelegramBotService:
    def __init__(self) -> None:
        self.sessions: dict[int, UserSession] = {}
        self.processed_updates: dict[int, float] = {}

    def _is_duplicate_update(self, update_id: int | None) -> bool:
        if update_id is None:
            return False
        now = time.time()
        stale = [uid for uid, ts in self.processed_updates.items() if (now - ts) > 600]
        for uid in stale:
            self.processed_updates.pop(uid, None)
        if update_id in self.processed_updates:
            return True
        self.processed_updates[update_id] = now
        return False

    def _get_session(self, user_id: int, chat_id: int) -> UserSession:
        sess = self.sessions.get(user_id)
        if not sess:
            sess = UserSession(user_id=user_id, chat_id=chat_id)
            self.sessions[user_id] = sess
        else:
            sess.chat_id = chat_id
            sess.updated_at = time.time()
        return sess

    def _is_user_allowed(self, user_id: int, config: TelegramConfig) -> bool:
        if not config.allowed_user_ids:
            return True
        return user_id in config.allowed_user_ids

    async def handle_update(
        self,
        update: dict[str, Any],
        client: TelegramClient,
        config: TelegramConfig,
    ) -> None:
        update_id = update.get("update_id")
        if self._is_duplicate_update(update_id):
            return

        if "message" in update:
            await self._handle_message(update["message"], client, config)
        elif "callback_query" in update:
            await self._handle_callback(update["callback_query"], client, config)

    async def _send_welcome(self, chat_id: int, client: TelegramClient) -> None:
        reply_keyboard = {
            "keyboard": [
                [{"text": "🏠 Home"}, {"text": "🎬 Download Video"}],
                [{"text": "🎙 SRT to MP3"}, {"text": "❓ Help"}],
            ],
            "resize_keyboard": True,
            "one_time_keyboard": False,
            "is_persistent": True,
        }
        await client.send_message(
            chat_id,
            "🎬 Welcome to StreamVault Voice & Video Bot!\n\n"
            "Choose what you would like to do:\n"
            "• 🎬 Download Video (YouTube, Facebook, TikTok)\n"
            "• 🎙 SRT to MP3 (Khmer Piseth & Sreymom voices)\n"
            "• 🏠 Home — Return to main menu anytime",
            reply_markup=reply_keyboard,
        )

    async def _send_help(self, chat_id: int, client: TelegramClient) -> None:
        await client.send_message(
            chat_id,
            "❓ How to use StreamVault Bot:\n\n"
            "🎬 Video Downloader:\n"
            "Tap [🎬 Download Video] and send a YouTube, Facebook, or TikTok link.\n\n"
            "🎙 SRT to MP3:\n"
            "Upload a .srt file (📎) or paste SRT text directly into this chat.\n\n"
            "Commands:\n"
            "/start — Main menu\n"
            "/help — Instructions\n"
            "/status — Check current job\n"
            "/cancel — Cancel your current job",
        )

    async def _send_status(self, sess: UserSession, chat_id: int, client: TelegramClient) -> None:
        if sess.active_job_id:
            job = job_manager.get_job(sess.active_job_id)
            if job:
                remaining = max(0, job.total_target - job.completed_count - job.failed_count)
                await client.send_message(
                    chat_id,
                    f"📊 Job Status ({job.job_id}): {job.status}\n"
                    f"• Total: {job.total_target}\n"
                    f"• Completed: {job.completed_count}\n"
                    f"• Remaining: {remaining}\n"
                    f"• Progress: {job.progress}%",
                )
                return
        await client.send_message(chat_id, f"📊 Current status: {sess.status_text}")

    async def _handle_message(
        self,
        message: dict[str, Any],
        client: TelegramClient,
        config: TelegramConfig,
    ) -> None:
        chat_id = message.get("chat", {}).get("id")
        user_id = message.get("from", {}).get("id")
        if not chat_id or not user_id:
            return

        if not self._is_user_allowed(user_id, config):
            await client.send_message(chat_id, "⛔ Access denied. Your Telegram user ID is not allowlisted.")
            return

        sess = self._get_session(user_id, chat_id)
        text = (message.get("text") or "").strip()

        if text.startswith("/start") or text == "🏠 Home":
            if text == "🏠 Home":
                await self._cancel_session_silent(sess)
            else:
                sess.mode = "idle"
            await self._send_welcome(chat_id, client)
            return

        if text.startswith("/help") or text == "❓ Help":
            await self._send_help(chat_id, client)
            return

        if text == "🎬 Download Video":
            sess.mode = "awaiting_video_url"
            await client.send_message(chat_id, "Send your YouTube, Facebook, or TikTok video link.")
            return

        if text == "🎙 SRT to MP3":
            sess.mode = "awaiting_srt"
            await client.send_message(
                chat_id,
                "🎙 SRT to MP3:\n\n"
                "Upload a .srt file using Telegram's attachment (📎) button, or paste your SRT text directly here.",
            )
            return

        if text.startswith("/status"):
            await self._send_status(sess, chat_id, client)
            return

        if text.startswith("/cancel"):
            await self._cancel_session(sess, client, chat_id)
            return

        if "document" in message:
            await self._handle_document(message["document"], sess, client, config)
            return

        if text:
            from app import detect_platform
            # If user is awaiting video URL or sent a URL directly
            platform, clean_url = detect_platform(text)
            if sess.mode == "awaiting_video_url" or platform in ("youtube", "facebook", "tiktok"):
                await self._handle_video_url(text, sess, client)
                return
            await self._process_srt_text(text, sess, client)
            return

        await client.send_message(
            chat_id,
            "Please send a video link, upload a .srt file (📎), or paste SRT text. Use /help for instructions.",
        )

    async def _cancel_session_silent(self, sess: UserSession) -> None:
        if sess.active_job_id:
            job = job_manager.get_job(sess.active_job_id)
            if job and job.status == "running":
                job_manager.stop_generation(job)
        sess.mode = "idle"
        sess.pending_subtitles = []
        sess.speaker_map = {}
        sess.pending_video_url = None
        sess.pending_formats = []
        sess.status_text = "Idle"

    async def _cancel_session(self, sess: UserSession, client: TelegramClient, chat_id: int) -> None:
        await self._cancel_session_silent(sess)
        sess.status_text = "Cancelled"
        await client.send_message(chat_id, "❌ Your current job has been cancelled.")

    async def _handle_video_url(
        self,
        raw_url: str,
        sess: UserSession,
        client: TelegramClient,
    ) -> None:
        from app import build_available_formats, classify_ytdlp_error, detect_platform, extract_info_sync

        chat_id = sess.chat_id
        platform, clean_url = detect_platform(raw_url)
        if platform not in ("youtube", "facebook", "tiktok"):
            await client.send_message(
                chat_id,
                "⚠️ Unsupported or invalid URL. Please send a valid YouTube, Facebook, or TikTok video link.",
            )
            return

        sess.mode = "idle"
        sess.status_text = f"Inspecting {platform} video"
        status_msg = await client.send_message(chat_id, f"⏳ Inspecting your {platform.title()} video. Please wait…")
        status_msg_id = status_msg.get("message_id")

        try:
            info = await asyncio.to_thread(extract_info_sync, clean_url)
            formats = build_available_formats(info)
            if not formats:
                raise RuntimeError("No downloadable MP4 formats found for this video.")
        except Exception as exc:
            sess.status_text = "Error"
            friendly = classify_ytdlp_error(str(exc))
            if status_msg_id:
                try:
                    await client.edit_message_text(chat_id, status_msg_id, f"⚠️ {friendly}")
                    return
                except Exception:
                    pass
            await client.send_message(chat_id, f"⚠️ {friendly}")
            return

        sess.pending_video_url = clean_url
        sess.pending_formats = formats[:4]
        title = (info.get("title") or "Video")[:80]

        buttons = [
            [{"text": f"📥 {fmt.get('quality') or fmt.get('label') or 'MP4'}", "callback_data": f"dl_fmt:{idx}"}]
            for idx, fmt in enumerate(sess.pending_formats)
        ]
        buttons.append([{"text": "❌ Cancel", "callback_data": "cancel_job"}])

        msg_text = f"🎬 {title}\n\nSelect video quality:"
        if status_msg_id:
            try:
                await client.edit_message_text(chat_id, status_msg_id, msg_text, reply_markup={"inline_keyboard": buttons})
                return
            except Exception:
                pass
        await client.send_message(chat_id, msg_text, reply_markup={"inline_keyboard": buttons})

    async def _download_and_send_video(
        self,
        sess: UserSession,
        fmt_idx: int,
        client: TelegramClient,
        status_msg_id: int | None,
    ) -> None:
        from app import classify_ytdlp_error, download_video_sync

        chat_id = sess.chat_id
        if not sess.pending_video_url or fmt_idx < 0 or fmt_idx >= len(sess.pending_formats):
            await client.send_message(chat_id, "⚠️ Video selection expired. Please send the link again.")
            return

        fmt = sess.pending_formats[fmt_idx]
        url = sess.pending_video_url
        height = int(fmt.get("height") or 0)
        quality_label = fmt.get("quality") or "Selected"
        primary_selector = fmt.get("format_id") or fmt.get("format_selector") or "best[ext=mp4]/best"
        sess.status_text = "Downloading video"

        if status_msg_id:
            try:
                await client.edit_message_text(chat_id, status_msg_id, f"⏳ Downloading {quality_label}. Please wait…")
            except Exception:
                pass

        # Build fallback chain: primary -> same height compatible -> next lower height -> best compatible
        attempts: list[tuple[str, str]] = [(primary_selector, quality_label)]
        if height > 0:
            attempts.append((
                f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/best[height<={height}][ext=mp4]/best[height<={height}]",
                f"{quality_label} (compatible)",
            ))
            for lower_idx in range(fmt_idx + 1, len(sess.pending_formats)):
                lf = sess.pending_formats[lower_idx]
                lf_sel = lf.get("format_id") or lf.get("format_selector")
                if lf_sel:
                    attempts.append((lf_sel, lf.get("quality") or f"{lf.get('height', '')}p"))
                    break
        attempts.append(("best[ext=mp4]/best", "Best compatible MP4"))

        tmp_dir = tempfile.mkdtemp(prefix="tg_dl_")
        try:
            file_path: Path | None = None
            used_label = quality_label
            last_exc: Exception | None = None

            for selector, label in attempts:
                try:
                    candidate, _title = await asyncio.to_thread(
                        download_video_sync, url, selector, tmp_dir
                    )
                    if candidate.exists() and candidate.stat().st_size > 0:
                        file_path = candidate
                        used_label = label
                        break
                except Exception as exc:
                    last_exc = exc
                    logger.warning("Download attempt (%s) failed: %s", label, type(exc).__name__)
                    continue

            if file_path is None:
                raise last_exc or RuntimeError("Format unavailable for this video.")

            size_bytes = file_path.stat().st_size
            if size_bytes > TELEGRAM_MAX_VIDEO_BYTES:
                await client.send_message(
                    chat_id,
                    "⚠️ File too large for Telegram (exceeds 50 MB bot upload limit). "
                    "Please choose a lower quality (e.g. 480p or 360p) or download it on the website.",
                )
                return

            sess.status_text = "Completed"
            if used_label != quality_label:
                await client.send_message(
                    chat_id,
                    f"✅ Download completed using fallback quality ({used_label})! Here is your video.",
                )
            else:
                await client.send_message(chat_id, "✅ Download completed! Here is your video.")

            try:
                await client.send_video(chat_id, file_path)
            except Exception:
                await client.send_document(chat_id, file_path)
        except Exception as exc:
            sess.status_text = "Error"
            logger.warning("Telegram video download failed: %s: %s", type(exc).__name__, str(exc)[:200])
            friendly = classify_ytdlp_error(str(exc))
            await client.send_message(chat_id, f"⚠️ Download failed: {friendly}")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    async def _handle_document(
        self,
        doc: dict[str, Any],
        sess: UserSession,
        client: TelegramClient,
        config: TelegramConfig,
    ) -> None:
        chat_id = sess.chat_id
        file_name = (doc.get("file_name") or "").strip()
        file_size = int(doc.get("file_size") or 0)
        file_id = doc.get("file_id")

        if not file_name.lower().endswith(".srt"):
            await client.send_message(chat_id, "⚠️ Unsupported file type. Please upload a valid .srt subtitle file.")
            return

        if file_size > config.max_srt_bytes:
            await client.send_message(chat_id, "⚠️ File is too large. Maximum allowed size is 2 MB.")
            return

        if not file_id:
            await client.send_message(chat_id, "⚠️ Could not read file_id from Telegram.")
            return

        sess.status_text = "SRT received"
        try:
            file_info = await client.get_file(file_id)
            file_path = file_info.get("file_path")
            if not file_path:
                raise ValueError("Missing file_path from Telegram.")
            raw_bytes = await client.download_file_bytes(file_path, config.max_srt_bytes)
            srt_text = raw_bytes.decode("utf-8-sig", errors="replace")
        except Exception as exc:
            sess.status_text = "Error"
            await client.send_message(chat_id, f"⚠️ Failed to download SRT file: {exc}")
            return

        await self._process_srt_text(srt_text, sess, client)

    async def _process_srt_text(
        self,
        raw_srt: str,
        sess: UserSession,
        client: TelegramClient,
    ) -> None:
        chat_id = sess.chat_id
        normalized_srt = SMART_ARROW_RE.sub("-->", raw_srt.strip())

        if not normalized_srt:
            await client.send_message(chat_id, "⚠️ Empty subtitle text. Please paste or upload valid SRT content.")
            return

        sess.status_text = "Parsing subtitles"
        parsed = parse_srt(normalized_srt)
        if not parsed:
            sess.status_text = "Invalid SRT"
            await client.send_message(
                chat_id,
                "⚠️ Invalid SRT format or invalid timestamps.\n\n"
                "Please use standard SRT format:\n"
                "1\n00:00:01,000 --> 00:00:04,000\nYour subtitle text here",
            )
            return

        sess.status_text = "Detecting characters"
        raw_subs = [
            {
                "id": str(i + 1),
                "index": item.index,
                "start_time": item.start_time,
                "end_time": item.end_time,
                "start_ms": item.start_ms,
                "end_ms": item.end_ms,
                "text": item.text,
            }
            for i, item in enumerate(parsed)
        ]
        assigned, speaker_map = assign_voices(raw_subs, default_voice=MALE_VOICE)
        sess.pending_subtitles = assigned
        sess.speaker_map = speaker_map
        sess.status_text = "Ready for confirmation"

        total_count = len(assigned)
        male_count = sum(1 for s in assigned if s["voice"] == MALE_VOICE)
        female_count = sum(1 for s in assigned if s["voice"] == FEMALE_VOICE)

        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "🎙 Generate Voice", "callback_data": "gen_voice"},
                    {"text": "❌ Cancel", "callback_data": "cancel_job"},
                ]
            ]
        }
        await client.send_message(
            chat_id,
            f"✅ SRT Parsed Successfully\n\n"
            f"📊 Total subtitles: {total_count}\n"
            f"👨 Male (Piseth): {male_count}\n"
            f"👩 Female (Sreymom): {female_count}",
            reply_markup=keyboard,
        )

    async def _handle_callback(
        self,
        callback: dict[str, Any],
        client: TelegramClient,
        config: TelegramConfig,
    ) -> None:
        cb_id = callback.get("id", "")
        data = callback.get("data", "")
        user_id = callback.get("from", {}).get("id")
        message = callback.get("message", {})
        chat_id = message.get("chat", {}).get("id")
        message_id = message.get("message_id")

        if not user_id or not chat_id:
            return

        if not self._is_user_allowed(user_id, config):
            await client.answer_callback_query(cb_id, "⛔ Unauthorized button press.")
            return

        sess = self._get_session(user_id, chat_id)
        if sess.user_id != user_id:
            await client.answer_callback_query(cb_id, "⛔ Unauthorized button press.")
            return

        if data == "menu_download_video":
            await client.answer_callback_query(cb_id)
            sess.mode = "awaiting_video_url"
            await client.send_message(chat_id, "Send your YouTube, Facebook, or TikTok video link.")
            return

        if data == "menu_srt_to_mp3":
            await client.answer_callback_query(cb_id)
            sess.mode = "awaiting_srt"
            await client.send_message(
                chat_id,
                "🎙 SRT to MP3:\n\n"
                "Upload a .srt file using Telegram's attachment (📎) button, or paste your SRT text directly here.",
            )
            return

        if data == "show_help":
            await client.answer_callback_query(cb_id)
            await self._send_help(chat_id, client)
            return

        if data == "cancel_job":
            await client.answer_callback_query(cb_id, "Cancelled")
            await self._cancel_session(sess, client, chat_id)
            return

        if data.startswith("dl_fmt:"):
            await client.answer_callback_query(cb_id, "⏳ Starting download...")
            try:
                fmt_idx = int(data.split(":", 1)[1])
            except ValueError:
                return
            sess.task = asyncio.create_task(
                self._download_and_send_video(sess, fmt_idx, client, message_id)
            )
            return

        if data == "gen_voice":
            if not sess.pending_subtitles:
                await client.answer_callback_query(cb_id, "⚠️ Expired or missing job.")
                await client.send_message(chat_id, "⚠️ Job expired or no pending SRT found. Please send your SRT again.")
                return

            if sess.active_job_id:
                existing = job_manager.get_job(sess.active_job_id)
                if existing and existing.status == "running":
                    await client.answer_callback_query(cb_id, "⏳ Generation already in progress.")
                    return

            await client.answer_callback_query(cb_id, "🎙 Starting voice generation...")
            job = job_manager.create_or_update_job(sess.pending_subtitles)
            sess.active_job_id = job.job_id
            job_manager.start_generation(job)
            sess.task = asyncio.create_task(
                self._monitor_and_deliver(sess, job.job_id, client, message_id)
            )

    async def _monitor_and_deliver(
        self,
        sess: UserSession,
        job_id: str,
        client: TelegramClient,
        status_message_id: int | None,
    ) -> None:
        chat_id = sess.chat_id
        last_pct = -1.0

        async def _update_progress(total: int, completed: int, failed: int, pct: float) -> None:
            remaining = max(0, total - completed - failed)
            msg = (
                "⏳ Generating Khmer Voice…\n\n"
                f"• Total subtitles: {total}\n"
                f"• Completed: {completed}\n"
                f"• Remaining: {remaining}\n"
                f"• Progress: {pct}%"
            )
            if status_message_id:
                try:
                    await client.edit_message_text(chat_id, status_message_id, msg)
                except Exception:
                    pass

        await _update_progress(len(sess.pending_subtitles), 0, 0, 0.0)

        timeout_sec = 300
        elapsed = 0
        while elapsed < timeout_sec:
            job = job_manager.get_job(job_id)
            if not job:
                await client.send_message(chat_id, "⚠️ Job expired or not found.")
                return
            if job.progress != last_pct:
                last_pct = job.progress
                await _update_progress(job.total_target, job.completed_count, job.failed_count, job.progress)
            if job.status != "running":
                break
            await asyncio.sleep(2)
            elapsed += 2

        job = job_manager.get_job(job_id)
        if not job:
            return

        if job.status == "running":
            job_manager.stop_generation(job)
            await client.send_message(chat_id, "⚠️ Generation timed out. Please try a shorter SRT.")
            return

        if job.status == "stopped":
            sess.status_text = "Cancelled"
            return

        if job.combined_mp3_path and job.combined_mp3_path.exists():
            sess.status_text = "Completed"
            try:
                await client.send_audio(
                    chat_id,
                    job.combined_mp3_path,
                    caption=(
                        "✅ Voice Generation Completed!\n\n"
                        f"🎧 Your MP3 is ready ({job.completed_count}/{job.total_target} subtitles)."
                    ),
                    title=f"StreamVault_SRT_{job.job_id}.mp3",
                )
            except Exception as exc:
                await client.send_message(chat_id, f"⚠️ MP3 generated, but delivery failed: {exc}")
        else:
            sess.status_text = "Failed"
            await client.send_message(
                chat_id,
                f"⚠️ Voice generation failed ({job.failed_count} failed). Please check your SRT text and try again.",
            )


telegram_bot_service = TelegramBotService()
