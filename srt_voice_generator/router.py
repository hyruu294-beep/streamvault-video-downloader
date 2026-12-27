"""FastAPI router for the standalone SRT to MP3 Voice Generator feature."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .character_assigner import FEMALE_VOICE, MALE_VOICE, assign_voices
from .job_manager import job_manager
from .srt_parser import export_srt, parse_srt

router = APIRouter(prefix="/api/srt-voice", tags=["SRT Voice Generator"])


class ParseSRTRequest(BaseModel):
    srt_text: str = Field(..., min_length=1)
    default_voice: str = Field(default=MALE_VOICE)


class SubtitlePayload(BaseModel):
    id: str | int
    start_time: str
    end_time: str
    text: str
    voice: str = MALE_VOICE
    spoken_text: Optional[str] = None


class GenerateRequest(BaseModel):
    job_id: Optional[str] = None
    subtitles: list[SubtitlePayload] = Field(..., min_length=1)
    target_ids: Optional[list[str]] = None


class ExportSRTRequest(BaseModel):
    subtitles: list[dict[str, Any]]


@router.post("/parse")
async def parse_srt_endpoint(req: ParseSRTRequest) -> dict[str, Any]:
    parsed = parse_srt(req.srt_text)
    if not parsed:
        raise HTTPException(status_code=400, detail="No valid SRT subtitles found. Please check the SRT format.")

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
    default_v = req.default_voice if req.default_voice in (MALE_VOICE, FEMALE_VOICE) else MALE_VOICE
    assigned, speaker_map = assign_voices(raw_subs, default_voice=default_v)
    return {
        "count": len(assigned),
        "subtitles": assigned,
        "speaker_map": speaker_map,
    }


@router.post("/generate")
async def generate_voices_endpoint(req: GenerateRequest) -> dict[str, Any]:
    subs_dicts = [s.model_dump() for s in req.subtitles]
    job = job_manager.create_or_update_job(subs_dicts, job_id=req.job_id)
    if job.status == "running":
        raise HTTPException(status_code=409, detail="Generation is already running for this job.")

    target_ids = [str(tid) for tid in req.target_ids] if req.target_ids is not None else None
    job_manager.start_generation(job, target_ids=target_ids)
    return {
        "job_id": job.job_id,
        "status": job.status,
        "total_target": job.total_target,
    }


@router.post("/stop/{job_id}")
async def stop_generation_endpoint(job_id: str) -> dict[str, Any]:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    job_manager.stop_generation(job)
    return {"job_id": job.job_id, "status": job.status}


@router.get("/status/{job_id}")
async def job_status_endpoint(job_id: str) -> dict[str, Any]:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return {
        "job_id": job.job_id,
        "status": job.status,
        "progress": job.progress,
        "total_target": job.total_target,
        "completed_count": job.completed_count,
        "failed_count": job.failed_count,
        "error_message": job.error_message,
        "has_combined_mp3": bool(job.combined_mp3_path and job.combined_mp3_path.exists()),
        "has_zip": bool(job.zip_path and job.zip_path.exists()),
        "subtitles": [
            {
                "id": s["id"],
                "index": s["index"],
                "status": s["status"],
                "error": s["error"],
                "has_audio": bool(s.get("audio_path") and Path(s["audio_path"]).exists()),
            }
            for s in job.subtitles
        ],
    }


@router.get("/download/individual/{job_id}/{sub_id}")
async def download_individual_mp3(job_id: str, sub_id: str) -> FileResponse:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    sub = next((s for s in job.subtitles if str(s["id"]) == str(sub_id)), None)
    if not sub or not sub.get("audio_path") or not Path(sub["audio_path"]).exists():
        raise HTTPException(status_code=404, detail="Audio file not found for this subtitle.")
    return FileResponse(
        path=sub["audio_path"],
        media_type="audio/mpeg",
        filename=f"subtitle_{sub['index']}.mp3",
    )


@router.get("/download/combined/{job_id}")
async def download_combined_mp3(job_id: str) -> FileResponse:
    job = job_manager.get_job(job_id)
    if not job or not job.combined_mp3_path or not job.combined_mp3_path.exists():
        raise HTTPException(status_code=404, detail="Combined MP3 is not ready yet.")
    return FileResponse(
        path=str(job.combined_mp3_path),
        media_type="audio/mpeg",
        filename="srt_combined_voice.mp3",
    )


@router.get("/download/zip/{job_id}")
async def download_zip_mp3(job_id: str) -> FileResponse:
    job = job_manager.get_job(job_id)
    if not job or not job.zip_path or not job.zip_path.exists():
        raise HTTPException(status_code=404, detail="ZIP archive is not ready yet.")
    return FileResponse(
        path=str(job.zip_path),
        media_type="application/zip",
        filename="srt_subtitles_mp3.zip",
    )


@router.post("/export-srt")
async def export_edited_srt(req: ExportSRTRequest) -> Response:
    content = export_srt(req.subtitles)
    return Response(
        content=content,
        media_type="application/x-subrip; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="edited_subtitles.srt"'},
    )
