"""Asynchronous job manager for AI Voice Studio generation tasks."""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from typing import Any

from .audio_engine import generate_clip, validate_rate, validate_volume
from .srt_parser import recompute_overlap_warnings
from .tts_adapters import ALLOWED_VOICE_IDS

ACTIVE_STATUSES = {"queued", "processing", "paused"}


class DuplicateJobError(RuntimeError):
    """Raised when a session already has an active generation job running."""


class JobManager:
    """Manages job lifecycle, duplicate prevention, pause/resume/cancel, and ETA tracking."""

    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        return self.jobs.get(job_id)

    def get_active_job_for_session(self, session_id: str) -> dict[str, Any] | None:
        for job in self.jobs.values():
            if job["session_id"] == session_id and job["status"] in ACTIVE_STATUSES:
                return job
        return None

    def public_job_snapshot(self, job: dict[str, Any]) -> dict[str, Any]:
        return {
            "job_id": job["job_id"],
            "session_id": job["session_id"],
            "mode": job["mode"],
            "status": job["status"],
            "total": job["total"],
            "completed": job["completed"],
            "succeeded": job["succeeded"],
            "failed": job["failed"],
            "skipped": job["skipped"],
            "current_subtitle_id": job["current_subtitle_id"],
            "progress_percent": job["progress_percent"],
            "eta_seconds": job["eta_seconds"],
            "error": job["error"],
            "failed_subtitles": job["failed_subtitles"],
            "target_ids": job["target_ids"],
            "rate": job["rate"],
            "volume": job["volume"],
            "created_at": job["created_at"],
            "updated_at": job["updated_at"],
        }

    def start_job(
        self,
        sess: dict[str, Any],
        audio_index: dict[str, Any],
        mode: str,
        target_ids: list[int],
        rate: str = "+0%",
        volume: str = "+0%",
    ) -> dict[str, Any]:
        session_id = sess["session_id"]
        existing = self.get_active_job_for_session(session_id)
        if existing:
            raise DuplicateJobError(
                f"A generation job ({existing['job_id']}) is already {existing['status']}. "
                "Please wait, pause/cancel it, or let it finish."
            )

        safe_rate = validate_rate(rate)
        safe_volume = validate_volume(volume)

        # Deduplicate while preserving subtitle order
        unique_ids = list(dict.fromkeys(int(i) for i in target_ids))
        if not unique_ids:
            raise ValueError("No matching subtitles to generate.")

        now = time.time()
        job_id = uuid.uuid4().hex[:12]
        job: dict[str, Any] = {
            "job_id": job_id,
            "session_id": session_id,
            "mode": mode,
            "status": "queued",
            "total": len(unique_ids),
            "completed": 0,
            "succeeded": 0,
            "failed": 0,
            "skipped": 0,
            "current_subtitle_id": None,
            "progress_percent": 0,
            "eta_seconds": None,
            "error": None,
            "failed_subtitles": [],
            "target_ids": unique_ids,
            "rate": safe_rate,
            "volume": safe_volume,
            "paused": False,
            "cancelled": False,
            "created_at": now,
            "updated_at": now,
        }
        self.jobs[job_id] = job
        task = asyncio.create_task(self._run(job, sess, audio_index))
        self.tasks[job_id] = task
        return job

    def pause(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        if not job:
            return None
        if job["status"] in ("queued", "processing"):
            job["paused"] = True
            job["status"] = "paused"
            job["updated_at"] = time.time()
        return job

    def resume(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        if not job:
            return None
        if job["status"] == "paused":
            job["paused"] = False
            job["status"] = "processing"
            job["updated_at"] = time.time()
        return job

    def cancel(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        if not job:
            return None
        if job["status"] in ACTIVE_STATUSES:
            job["cancelled"] = True
            job["paused"] = False
            job["status"] = "cancelled"
            job["current_subtitle_id"] = None
            job["eta_seconds"] = None
            job["updated_at"] = time.time()
        return job

    async def _run(
        self,
        job: dict[str, Any],
        sess: dict[str, Any],
        audio_index: dict[str, Any],
    ) -> None:
        session_id = sess["session_id"]
        clips_dir = sess["dir"] / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)

        id_set = set(job["target_ids"])
        targets = [s for s in sess["subtitles"] if int(s["id"]) in id_set]
        job["total"] = len(targets)
        job["status"] = "processing"
        job["updated_at"] = time.time()

        started_processing = time.monotonic()
        processed_durations: list[float] = []

        try:
            for idx, sub in enumerate(targets, start=1):
                while job.get("paused") and not job.get("cancelled"):
                    job["status"] = "paused"
                    job["eta_seconds"] = None
                    job["updated_at"] = time.time()
                    await asyncio.sleep(0.25)

                if job.get("cancelled"):
                    job["status"] = "cancelled"
                    job["current_subtitle_id"] = None
                    job["eta_seconds"] = None
                    job["updated_at"] = time.time()
                    return

                item_start = time.monotonic()
                job["status"] = "processing"
                job["current_subtitle_id"] = sub["id"]
                job["updated_at"] = time.time()

                text = (sub.get("subtitle_text") or sub.get("original_text") or "").strip()
                voice_id = sub.get("assigned_voice")

                if not text:
                    sub["status"] = "empty"
                    sub["error"] = "Empty subtitle text; skipped."
                    job["skipped"] += 1
                    job["completed"] = idx
                    job["progress_percent"] = int(round((idx / max(1, job["total"])) * 100))
                    continue

                if not voice_id or voice_id not in ALLOWED_VOICE_IDS:
                    sub["status"] = "failed"
                    err_msg = (
                        "No valid voice assigned. Please assign a character/gender "
                        "(Piseth or Sreymom) before generating audio."
                    )
                    sub["error"] = err_msg
                    job["failed"] += 1
                    job["failed_subtitles"].append({"subtitle_id": sub["id"], "error": err_msg})
                    job["completed"] = idx
                    job["progress_percent"] = int(round((idx / max(1, job["total"])) * 100))
                    continue

                cache_key = hashlib.sha256(
                    f"{text}|{voice_id}|{job['rate']}|{job['volume']}".encode("utf-8")
                ).hexdigest()[:16]
                out_mp3 = clips_dir / f"sub_{int(sub['id'])}_{cache_key}.mp3"

                try:
                    sub["status"] = "processing"
                    if cache_key in sess["cache"] and out_mp3.exists() and out_mp3.stat().st_size > 0:
                        dur_ms = sess["cache"][cache_key]
                    else:
                        dur_ms = await generate_clip(
                            text=text,
                            voice_id=voice_id,
                            out_mp3=out_mp3,
                            rate=job["rate"],
                            volume=job["volume"],
                        )
                        sess["cache"][cache_key] = dur_ms

                    if job.get("cancelled"):
                        job["status"] = "cancelled"
                        job["current_subtitle_id"] = None
                        job["eta_seconds"] = None
                        job["updated_at"] = time.time()
                        return

                    audio_id = f"clip_{session_id}_{int(sub['id'])}_{cache_key}"
                    audio_index[audio_id] = out_mp3
                    sub["audio_id"] = audio_id
                    sub["audio_duration_ms"] = dur_ms
                    sub["status"] = "done"
                    sub["error"] = None
                    job["succeeded"] += 1
                except Exception as exc:
                    err_msg = str(exc)
                    sub["status"] = "failed"
                    sub["error"] = err_msg
                    job["failed"] += 1
                    job["failed_subtitles"].append({"subtitle_id": sub["id"], "error": err_msg})

                processed_durations.append(time.monotonic() - item_start)
                job["completed"] = idx
                job["progress_percent"] = int(round((idx / max(1, job["total"])) * 100))
                remaining = job["total"] - idx
                if remaining > 0 and processed_durations:
                    avg_sec = sum(processed_durations[-10:]) / min(len(processed_durations), 10)
                    job["eta_seconds"] = max(1, int(round(remaining * avg_sec)))
                else:
                    job["eta_seconds"] = 0
                job["updated_at"] = time.time()

            recompute_overlap_warnings(sess["subtitles"])
            job["current_subtitle_id"] = None
            job["eta_seconds"] = 0
            if job["succeeded"] == 0 and job["failed"] > 0:
                job["status"] = "failed"
                job["error"] = "All subtitle generations failed. Review subtitle errors and retry."
            else:
                job["status"] = "completed"
            job["updated_at"] = time.time()
            job["elapsed_seconds"] = round(time.monotonic() - started_processing, 2)
        except Exception as exc:
            job["status"] = "failed"
            job["error"] = f"Unexpected job error: {exc}"
            job["current_subtitle_id"] = None
            job["eta_seconds"] = None
            job["updated_at"] = time.time()
        finally:
            self.tasks.pop(job["job_id"], None)


job_manager = JobManager()
