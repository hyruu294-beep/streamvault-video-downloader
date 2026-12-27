"""Telegram Bot update handlers sharing the srt_voice_generator backend."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from srt_voice_generator.character_assigner import FEMALE_VOICE, MALE_VOICE, assign_voices
from srt_voice_generator.job_manager import job_manager
from srt_voice_generator.srt_parser import parse_srt

from .client import TelegramClient
from .config import TelegramConfig


@dataclass
class UserSession:
    user_id: int
    chat_id: int
    pending_subtitles: list[dict[str, Any]] = field(default_factory=list)
    speaker_map: dict[str, str] = field(default_factory=dict)
    active_job_id: str | None = None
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
        # Prune old update IDs (>10 min)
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
            await client.send_message(chat_id, "Access denied. Your Telegram user ID is not allowlisted.")
            return

        sess = self._get_session(user_id, chat_id)
        text = (message.get("text") or "").strip()

        if text.startswith("/start"):
            await client.send_message(
                chat_id,
                "Welcome to StreamVault Voice Bot!\n\n"
                "Send me an .srt subtitle file (Khmer, Chinese, English, or mixed) and I will convert it into natural MP3 speech.\n\n"
                "Supported Khmer Voices:\n"
                f"• Male: {MALE_VOICE} (Piseth)\n"
                f"• Female: {FEMALE_VOICE} (Sreymom)\n\n"
                "Commands: /help, /status, /cancel",
            )
            return

        if text.startswith("/help"):
            await client.send_message(
                chat_id,
                "How to use StreamVault Voice Bot:\n"
                "1. Send a valid .srt file (max 2 MB).\n"
                "2. Review the detected subtitles & characters.\n"
                "3. Tap [ Generate Voice ] to synthesize and receive your combined MP3.\n\n"
                "Supported SRT format:\n"
                "1\n00:00:01,000 --> 00:00:04,000\nPiseth: សួស្តី!\n\n"
                "Commands:\n/status — Check current job\n/cancel — Cancel pending/running job",
            )
            return

        if text.startswith("/status"):
            if sess.active_job_id:
                job = job_manager.get_job(sess.active_job_id)
                if job:
                    await client.send_message(
                        chat_id,
                        f"Job {job.job_id}: {job.status} ({job.progress}%)\n"
                        f"Completed: {job.completed_count}/{job.total_target}, Failed: {job.failed_count}",
                    )
                    return
            await client.send_message(chat_id, f"Current status: {sess.status_text}")
            return

        if text.startswith("/cancel"):
            await self._cancel_session(sess, client, chat_id)
            return

        if "document" in message:
            await self._handle_document(message["document"], sess, client, config)
            return

        await client.send_message(
            chat_id,
            "Please send an .srt file to generate voice, or use /help for instructions.",
        )

    async def _cancel_session(self, sess: UserSession, client: TelegramClient, chat_id: int) -> None:
        if sess.active_job_id:
            job = job_manager.get_job(sess.active_job_id)
            if job and job.status == "running":
                job_manager.stop_generation(job)
        sess.pending_subtitles = []
        sess.speaker_map = {}
        sess.status_text = "Cancelled"
        await client.send_message(chat_id, "Your current job has been cancelled.")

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
            await client.send_message(chat_id, "Invalid file type. Please send a .srt subtitle file.")
            return

        if file_size > config.max_srt_bytes:
            await client.send_message(chat_id, "File is too large. Maximum allowed size is 2 MB.")
            return

        if not file_id:
            await client.send_message(chat_id, "Could not read file_id from Telegram.")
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
            await client.send_message(chat_id, f"Failed to download SRT file: {exc}")
            return

        sess.status_text = "Parsing subtitles"
        parsed = parse_srt(srt_text)
        if not parsed:
            sess.status_text = "Invalid SRT"
            await client.send_message(chat_id, "No valid subtitles found in this .srt file. Please check its format.")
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

        male_count = sum(1 for s in assigned if s["voice"] == MALE_VOICE)
        female_count = sum(1 for s in assigned if s["voice"] == FEMALE_VOICE)

        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "Generate Voice", "callback_data": "gen_voice"},
                    {"text": "Cancel", "callback_data": "cancel_job"},
                ]
            ]
        }
        await client.send_message(
            chat_id,
            f"SRT received & parsed: {len(assigned)} subtitles.\n"
            f"• Male ({MALE_VOICE}): {male_count}\n"
            f"• Female ({FEMALE_VOICE}): {female_count}\n\n"
            "Press Generate Voice to start.",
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
            await client.answer_callback_query(cb_id, "Access denied.")
            return

        sess = self._get_session(user_id, chat_id)

        if data == "cancel_job":
            await client.answer_callback_query(cb_id, "Cancelled")
            await self._cancel_session(sess, client, chat_id)
            return

        if data == "gen_voice":
            if not sess.pending_subtitles:
                await client.answer_callback_query(cb_id, "No pending SRT found.")
                await client.send_message(chat_id, "Please send an .srt file first.")
                return

            if sess.active_job_id:
                existing = job_manager.get_job(sess.active_job_id)
                if existing and existing.status == "running":
                    await client.answer_callback_query(cb_id, "Generation already in progress.")
                    return

            await client.answer_callback_query(cb_id, "Starting voice generation...")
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
        try:
            if status_message_id:
                await client.edit_message_text(
                    chat_id,
                    status_message_id,
                    "Generating male & female voices... 0%",
                )
        except Exception:
            pass

        timeout_sec = 300
        elapsed = 0
        while elapsed < timeout_sec:
            job = job_manager.get_job(job_id)
            if not job:
                await client.send_message(chat_id, "Job expired or not found.")
                return
            if job.status != "running":
                break
            await asyncio.sleep(2)
            elapsed += 2

        job = job_manager.get_job(job_id)
        if not job:
            return

        if job.status == "running":
            job_manager.stop_generation(job)
            await client.send_message(chat_id, "Generation timed out. Please try a shorter SRT.")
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
                    caption=f"Completed! ({job.completed_count}/{job.total_target} subtitles synthesized)",
                )
            except Exception as exc:
                await client.send_message(chat_id, f"MP3 generated, but delivery failed: {exc}")
        else:
            sess.status_text = "Failed"
            await client.send_message(
                chat_id,
                f"Voice generation failed ({job.failed_count} failed). Please check your SRT text and try again.",
            )


telegram_bot_service = TelegramBotService()
