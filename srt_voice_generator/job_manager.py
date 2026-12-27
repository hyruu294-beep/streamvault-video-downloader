"""Job manager for SRT-to-MP3 voice generation with progress, stop, retry, and cleanup."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .audio_merger import combine_subtitles_to_mp3, create_zip_archive
from .srt_parser import parse_timestamp_ms
from .tts_service import FEMALE_VOICE, MALE_VOICE, synthesize_subtitle_mp3

JOB_TTL_SECONDS = 3600  # 1 hour


@dataclass
class VoiceJob:
    job_id: str
    work_dir: Path
    subtitles: list[dict[str, Any]]
    status: str = "idle"  # idle | running | stopped | completed | error
    progress: float = 0.0
    total_target: int = 0
    completed_count: int = 0
    failed_count: int = 0
    error_message: str | None = None
    combined_mp3_path: Path | None = None
    zip_path: Path | None = None
    cancel_requested: bool = False
    created_at: float = field(default_factory=time.time)
    task: asyncio.Task | None = None


class JobManager:
    def __init__(self) -> None:
        self.jobs: dict[str, VoiceJob] = {}
        self.base_tmp = Path(tempfile.gettempdir()) / "streamvault_srt_voice"
        self.base_tmp.mkdir(parents=True, exist_ok=True)

    def cleanup_expired(self) -> None:
        now = time.time()
        expired_ids = [
            jid for jid, job in self.jobs.items()
            if (now - job.created_at) > JOB_TTL_SECONDS and job.status != "running"
        ]
        for jid in expired_ids:
            job = self.jobs.pop(jid, None)
            if job and job.work_dir.exists():
                shutil.rmtree(job.work_dir, ignore_errors=True)

    def get_job(self, job_id: str) -> VoiceJob | None:
        return self.jobs.get(job_id)

    def create_or_update_job(self, subtitles: list[dict[str, Any]], job_id: str | None = None) -> VoiceJob:
        self.cleanup_expired()
        if job_id and job_id in self.jobs:
            job = self.jobs[job_id]
            # Preserve already-generated audio paths if text & voice didn't change
            old_by_id = {str(s.get("id")): s for s in job.subtitles}
            merged: list[dict[str, Any]] = []
            for idx, sub in enumerate(subtitles, start=1):
                sid = str(sub.get("id", idx))
                old = old_by_id.get(sid)
                voice = sub.get("voice", MALE_VOICE)
                if voice not in (MALE_VOICE, FEMALE_VOICE):
                    voice = MALE_VOICE
                text = str(sub.get("text", "")).strip()
                spoken_text = str(sub.get("spoken_text") or text).strip()
                start_time = str(sub.get("start_time", "00:00:00,000"))
                end_time = str(sub.get("end_time", "00:00:02,000"))
                try:
                    start_ms = parse_timestamp_ms(start_time)
                except ValueError:
                    start_ms = int(sub.get("start_ms", 0))
                try:
                    end_ms = parse_timestamp_ms(end_time)
                except ValueError:
                    end_ms = int(sub.get("end_ms", start_ms + 2000))

                entry: dict[str, Any] = {
                    "id": sid,
                    "index": idx,
                    "start_time": start_time,
                    "end_time": end_time,
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "text": text,
                    "spoken_text": spoken_text,
                    "voice": voice,
                    "status": "pending",
                    "error": None,
                    "audio_path": None,
                }
                if (
                    old
                    and old.get("status") == "done"
                    and old.get("text") == text
                    and old.get("voice") == voice
                    and old.get("audio_path")
                    and Path(old["audio_path"]).exists()
                ):
                    entry["status"] = "done"
                    entry["audio_path"] = old["audio_path"]
                merged.append(entry)
            job.subtitles = merged
            job.combined_mp3_path = None
            job.zip_path = None
            return job

        new_id = job_id or uuid.uuid4().hex[:12]
        work_dir = self.base_tmp / new_id
        work_dir.mkdir(parents=True, exist_ok=True)
        normalized: list[dict[str, Any]] = []
        for idx, sub in enumerate(subtitles, start=1):
            sid = str(sub.get("id", idx))
            voice = sub.get("voice", MALE_VOICE)
            if voice not in (MALE_VOICE, FEMALE_VOICE):
                voice = MALE_VOICE
            text = str(sub.get("text", "")).strip()
            spoken_text = str(sub.get("spoken_text") or text).strip()
            start_time = str(sub.get("start_time", "00:00:00,000"))
            end_time = str(sub.get("end_time", "00:00:02,000"))
            try:
                start_ms = parse_timestamp_ms(start_time)
            except ValueError:
                start_ms = int(sub.get("start_ms", 0))
            try:
                end_ms = parse_timestamp_ms(end_time)
            except ValueError:
                end_ms = int(sub.get("end_ms", start_ms + 2000))

            normalized.append(
                {
                    "id": sid,
                    "index": idx,
                    "start_time": start_time,
                    "end_time": end_time,
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "text": text,
                    "spoken_text": spoken_text,
                    "voice": voice,
                    "status": "pending",
                    "error": None,
                    "audio_path": None,
                }
            )
        job = VoiceJob(job_id=new_id, work_dir=work_dir, subtitles=normalized)
        self.jobs[new_id] = job
        return job

    def start_generation(self, job: VoiceJob, target_ids: list[str] | None = None) -> None:
        if job.status == "running":
            return
        job.cancel_requested = False
        job.status = "running"
        job.error_message = None
        job.combined_mp3_path = None
        job.zip_path = None

        target_set = set(target_ids) if target_ids is not None else None
        targets = [
            s for s in job.subtitles
            if target_set is None or str(s["id"]) in target_set
        ]
        job.total_target = len(targets)
        job.completed_count = 0
        job.failed_count = 0
        job.progress = 0.0

        for s in targets:
            s["status"] = "queued"
            s["error"] = None

        job.task = asyncio.create_task(self._run_job(job, targets))

    def stop_generation(self, job: VoiceJob) -> None:
        job.cancel_requested = True
        if job.status == "running":
            job.status = "stopped"

    async def _run_job(self, job: VoiceJob, targets: list[dict[str, Any]]) -> None:
        audio_dir = job.work_dir / "clips"
        audio_dir.mkdir(parents=True, exist_ok=True)
        total = max(1, len(targets))

        for i, sub in enumerate(targets):
            if job.cancel_requested:
                sub["status"] = "pending"
                job.status = "stopped"
                return

            sub["status"] = "generating"
            out_path = audio_dir / f"sub_{sub['id']}.mp3"
            spoken = sub.get("spoken_text") or sub.get("text") or ""
            try:
                await synthesize_subtitle_mp3(spoken, sub["voice"], out_path)
                sub["audio_path"] = str(out_path)
                sub["status"] = "done"
                sub["error"] = None
                job.completed_count += 1
            except Exception as exc:
                sub["status"] = "failed"
                sub["error"] = str(exc)
                job.failed_count += 1

            job.progress = round(((i + 1) / total) * 100.0, 1)

        # Combine all available generated clips in original subtitle order
        try:
            any_done = any(s.get("audio_path") and Path(s["audio_path"]).exists() for s in job.subtitles)
            if any_done:
                combined_path = job.work_dir / "combined_voice.mp3"
                await combine_subtitles_to_mp3(job.subtitles, job.work_dir, combined_path)
                job.combined_mp3_path = combined_path

                zip_path = job.work_dir / "all_subtitles_mp3.zip"
                create_zip_archive(job.subtitles, zip_path)
                job.zip_path = zip_path
        except Exception as exc:
            job.error_message = f"Audio merge warning: {exc}"

        job.status = "completed"
        job.progress = 100.0


job_manager = JobManager()
