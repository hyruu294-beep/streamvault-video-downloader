"""FastAPI router for StreamVault V2 — AI Voice Studio."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .audio_engine import generate_clip, mix_timeline_audio_sync, package_individual_clips_zip
from .character_memory import CharacterMemory
from .gemini_analyzer import analyze_video_and_match_srt_sync
from .srt_parser import parse_srt
from .tts_adapters import TTSUnavailableError, tts_manager

router = APIRouter(prefix="/api/voice", tags=["AI Voice Studio"])

VOICE_TMP_ROOT = Path(tempfile.gettempdir()) / "streamvault_voice_studio"
VOICE_TMP_ROOT.mkdir(parents=True, exist_ok=True)

ALLOWED_VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
MAX_VIDEO_BYTES = 200 * 1024 * 1024  # 200 MB safe limit for Render

# In-memory session & job store (ephemeral, paired with temp dir)
SESSIONS: dict[str, dict[str, Any]] = {}
JOBS: dict[str, dict[str, Any]] = {}
AUDIO_INDEX: dict[str, Path] = {}
EXPORT_INDEX: dict[str, tuple[Path, str]] = {}


def _get_session(session_id: str) -> dict[str, Any]:
    sess = SESSIONS.get(session_id)
    if not sess:
        sess_dir = VOICE_TMP_ROOT / session_id
        sess_dir.mkdir(parents=True, exist_ok=True)
        sess = {
            "session_id": session_id,
            "dir": sess_dir,
            "video_path": None,
            "video_name": None,
            "video_size": 0,
            "subtitles": [],
            "memory": CharacterMemory(),
            "default_male_voice": "kh001_ultra_lite_v2",
            "default_female_voice": "km-KH-SreymomNeural",
            "rate": "+0%",
            "volume": "+0%",
            "cache": {},
        }
        SESSIONS[session_id] = sess
    return sess


class SrtParseRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)
    srt_text: str = Field(..., min_length=1, max_length=500_000)


class AnalyzeRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)
    default_male_voice: str = Field(default="kh001_ultra_lite_v2")


class CharacterUpdateRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)
    gender: Optional[str] = None
    assigned_voice: Optional[str] = None
    description: Optional[str] = None


class MergeCharactersRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)
    source_id: str
    target_id: str


class SplitCharacterRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)
    subtitle_ids: list[int]
    new_gender: str = Field(default="unknown")


class SubtitleUpdateRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)
    subtitle_id: int
    khmer_text: Optional[str] = None
    character_id: Optional[str] = None
    gender: Optional[str] = None
    assigned_voice: Optional[str] = None


class GenerateRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)
    mode: str = Field(default="all")  # all | male | female | selected | retry
    subtitle_ids: list[int] = Field(default_factory=list)
    rate: str = Field(default="+0%")
    volume: str = Field(default="+0%")


class PreviewVoiceRequest(BaseModel):
    voice_id: str
    text: str = Field(default="សួស្តី! នេះជាការសាកល្បងសំឡេងខ្មែរ។", max_length=300)
    rate: str = Field(default="+0%")
    volume: str = Field(default="+0%")


class ExportRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)
    export_type: str = Field(default="mixed_mp3")  # mixed_mp3 | mixed_wav | male_mp3 | female_mp3 | individual_zip


@router.get("/voices")
async def list_voices() -> dict[str, Any]:
    return {"voices": tts_manager.list_voices()}


@router.post("/preview")
async def preview_voice(payload: PreviewVoiceRequest) -> dict[str, Any]:
    try:
        tts_manager.get_adapter(payload.voice_id)
    except TTSUnavailableError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    audio_id = f"prev_{uuid.uuid4().hex[:12]}"
    out_path = VOICE_TMP_ROOT / f"{audio_id}.mp3"
    try:
        await generate_clip(payload.text, payload.voice_id, out_path, rate=payload.rate, volume=payload.volume)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Preview failed: {exc}")

    AUDIO_INDEX[audio_id] = out_path
    return {"audio_id": audio_id, "url": f"/api/voice/audio/{audio_id}"}


@router.post("/upload")
async def upload_video(
    session_id: str = Form(...),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported video format '{ext}'. Allowed: {', '.join(sorted(ALLOWED_VIDEO_EXTS))}",
        )

    sess = _get_session(session_id)
    safe_name = f"input_video{ext}"
    dest = sess["dir"] / safe_name

    total_bytes = 0
    try:
        with open(dest, "wb") as out_f:
            while chunk := await file.read(1024 * 512):
                total_bytes += len(chunk)
                if total_bytes > MAX_VIDEO_BYTES:
                    out_f.close()
                    dest.unlink(missing_ok=True)
                    raise HTTPException(
                        status_code=413,
                        detail="Video exceeds the 200 MB server upload limit.",
                    )
                out_f.write(chunk)
    finally:
        await file.close()

    sess["video_path"] = dest
    sess["video_name"] = Path(file.filename or safe_name).name
    sess["video_size"] = total_bytes

    return {
        "session_id": session_id,
        "video_name": sess["video_name"],
        "video_size": total_bytes,
        "gemini_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
    }


@router.delete("/video/{session_id}")
async def remove_video(session_id: str) -> dict[str, Any]:
    sess = _get_session(session_id)
    if sess["video_path"] and Path(sess["video_path"]).exists():
        Path(sess["video_path"]).unlink(missing_ok=True)
    sess["video_path"] = None
    sess["video_name"] = None
    sess["video_size"] = 0
    return {"status": "removed"}


@router.post("/srt/parse")
async def parse_srt_endpoint(payload: SrtParseRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    parsed = parse_srt(payload.srt_text)
    sess["subtitles"] = parsed["subtitles"]
    return parsed


@router.post("/analyze")
async def analyze_video_endpoint(payload: AnalyzeRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    if not sess["video_path"] or not Path(sess["video_path"]).exists():
        raise HTTPException(status_code=400, detail="Please upload a video first.")
    if not sess["subtitles"]:
        raise HTTPException(status_code=400, detail="Please paste or upload an SRT subtitle file first.")

    sess["default_male_voice"] = payload.default_male_voice

    try:
        result = await asyncio.to_thread(
            analyze_video_and_match_srt_sync,
            Path(sess["video_path"]),
            sess["subtitles"],
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Gemini analysis failed: {exc}")

    memory: CharacterMemory = sess["memory"]
    memory.load_characters(result.get("characters", []), default_male_voice=payload.default_male_voice)

    match_map = {m.get("id"): m for m in result.get("matches", []) if m.get("id") is not None}
    for sub in sess["subtitles"]:
        m = match_map.get(sub["id"])
        if m:
            sub["character_id"] = m.get("character_id") or "UNKNOWN"
            sub["gender"] = (m.get("gender") or "unknown").lower()
            sub["confidence"] = (m.get("confidence") or "low").lower()

    memory.apply_to_subtitles(sess["subtitles"], default_male_voice=payload.default_male_voice)

    return {
        "characters": list(memory.characters.values()),
        "subtitles": sess["subtitles"],
    }


@router.put("/characters/{character_id}")
async def update_character_endpoint(character_id: str, payload: CharacterUpdateRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    memory: CharacterMemory = sess["memory"]
    char = memory.update_character(
        character_id,
        gender=payload.gender,
        assigned_voice=payload.assigned_voice,
        description=payload.description,
    )
    memory.apply_to_subtitles(sess["subtitles"], default_male_voice=sess["default_male_voice"])
    return {
        "character": char,
        "characters": list(memory.characters.values()),
        "subtitles": sess["subtitles"],
    }


@router.post("/characters/merge")
async def merge_characters_endpoint(payload: MergeCharactersRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    memory: CharacterMemory = sess["memory"]
    sess["subtitles"] = memory.merge_characters(payload.source_id, payload.target_id, sess["subtitles"])
    return {
        "characters": list(memory.characters.values()),
        "subtitles": sess["subtitles"],
    }


@router.post("/characters/split")
async def split_character_endpoint(payload: SplitCharacterRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    memory: CharacterMemory = sess["memory"]
    new_id, subs = memory.split_character(
        payload.subtitle_ids,
        payload.new_gender,
        sess["subtitles"],
        default_male_voice=sess["default_male_voice"],
    )
    sess["subtitles"] = subs
    return {
        "new_character_id": new_id,
        "characters": list(memory.characters.values()),
        "subtitles": sess["subtitles"],
    }


@router.put("/subtitles/update")
async def update_subtitle_endpoint(payload: SubtitleUpdateRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    memory: CharacterMemory = sess["memory"]
    target = next((s for s in sess["subtitles"] if s["id"] == payload.subtitle_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Subtitle not found.")

    if payload.khmer_text is not None:
        target["khmer_text"] = payload.khmer_text
    if payload.character_id is not None:
        target["character_id"] = payload.character_id
    if payload.gender is not None:
        target["gender"] = payload.gender
    if payload.assigned_voice is not None:
        target["assigned_voice"] = payload.assigned_voice

    if target["character_id"] != "UNKNOWN":
        memory.ensure_character(
            target["character_id"],
            gender=target["gender"],
            default_male_voice=sess["default_male_voice"],
        )

    return {"subtitle": target, "characters": list(memory.characters.values())}


async def _run_generation_job(job_id: str, session_id: str, target_ids: list[int], rate: str, volume: str) -> None:
    job = JOBS[job_id]
    sess = _get_session(session_id)
    job["status"] = "running"

    clips_dir = sess["dir"] / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)

    id_set = set(target_ids)
    targets = [s for s in sess["subtitles"] if s["id"] in id_set]
    job["total"] = len(targets)

    for idx, sub in enumerate(targets, start=1):
        while job.get("paused"):
            job["status"] = "paused"
            await asyncio.sleep(0.4)
        if job.get("cancelled"):
            job["status"] = "cancelled"
            return

        job["status"] = "running"
        text = (sub.get("khmer_text") or sub.get("original_text") or "").strip()
        voice_id = sub.get("assigned_voice") or "km-KH-SreymomNeural"

        if not text:
            sub["status"] = "skipped"
            job["completed"] = idx
            continue

        cache_key = hashlib.sha256(f"{text}|{voice_id}|{rate}|{volume}".encode("utf-8")).hexdigest()[:16]
        out_mp3 = clips_dir / f"sub_{sub['id']}_{cache_key}.mp3"

        try:
            if cache_key in sess["cache"] and out_mp3.exists():
                dur_ms = sess["cache"][cache_key]
            else:
                dur_ms = await generate_clip(text, voice_id, out_mp3, rate=rate, volume=volume)
                sess["cache"][cache_key] = dur_ms

            audio_id = f"clip_{session_id}_{sub['id']}_{cache_key}"
            AUDIO_INDEX[audio_id] = out_mp3
            sub["audio_id"] = audio_id
            sub["audio_duration_ms"] = dur_ms
            sub["overflow_warning"] = bool(sub["duration_ms"] > 0 and dur_ms > sub["duration_ms"])
            sub["status"] = "done"
            sub["error"] = None
        except Exception as exc:
            sub["status"] = "failed"
            sub["error"] = str(exc)
            job["failed"] += 1

        job["completed"] = idx

    job["status"] = "completed"


@router.post("/generate")
async def start_generation(payload: GenerateRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    subs = sess["subtitles"]
    if not subs:
        raise HTTPException(status_code=400, detail="No subtitles loaded.")

    if payload.mode == "male":
        target_ids = [s["id"] for s in subs if s.get("gender") == "male"]
    elif payload.mode == "female":
        target_ids = [s["id"] for s in subs if s.get("gender") == "female"]
    elif payload.mode == "selected":
        target_ids = payload.subtitle_ids
    elif payload.mode == "retry":
        target_ids = [s["id"] for s in subs if s.get("status") == "failed"]
    else:
        target_ids = [s["id"] for s in subs]

    if not target_ids:
        raise HTTPException(status_code=400, detail="No matching subtitles to generate.")

    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {
        "job_id": job_id,
        "session_id": payload.session_id,
        "status": "queued",
        "total": len(target_ids),
        "completed": 0,
        "failed": 0,
        "paused": False,
        "cancelled": False,
    }
    asyncio.create_task(_run_generation_job(job_id, payload.session_id, target_ids, payload.rate, payload.volume))
    return JOBS[job_id]


@router.get("/jobs/{job_id}")
async def get_job_status(job_id: str) -> dict[str, Any]:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    sess = _get_session(job["session_id"])
    return {**job, "subtitles": sess["subtitles"]}


@router.post("/jobs/{job_id}/pause")
async def pause_job(job_id: str) -> dict[str, Any]:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    job["paused"] = True
    return job


@router.post("/jobs/{job_id}/resume")
async def resume_job(job_id: str) -> dict[str, Any]:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    job["paused"] = False
    return job


@router.get("/audio/{audio_id}")
async def get_audio_clip(audio_id: str):
    path = AUDIO_INDEX.get(audio_id)
    if not path or not path.exists():
        raise HTTPException(status_code=404, detail="Audio clip not found.")
    return FileResponse(str(path), media_type="audio/mpeg")


@router.post("/export")
async def export_audio(payload: ExportRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    subs = sess["subtitles"]
    clips = []
    for s in subs:
        aid = s.get("audio_id")
        if aid and aid in AUDIO_INDEX and AUDIO_INDEX[aid].exists():
            clips.append({**s, "path": AUDIO_INDEX[aid]})

    if payload.export_type == "male_mp3":
        clips = [c for c in clips if c.get("gender") == "male"]
    elif payload.export_type == "female_mp3":
        clips = [c for c in clips if c.get("gender") == "female"]

    if not clips:
        raise HTTPException(status_code=400, detail="No generated audio clips available for this export.")

    export_id = uuid.uuid4().hex[:12]
    export_dir = sess["dir"] / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)

    try:
        if payload.export_type == "individual_zip":
            out_file = export_dir / f"clips_{export_id}.zip"
            await asyncio.to_thread(package_individual_clips_zip, clips, out_file)
            dl_name = "streamvault_khmer_clips.zip"
        elif payload.export_type == "mixed_wav":
            out_file = export_dir / f"mixed_{export_id}.wav"
            await asyncio.to_thread(mix_timeline_audio_sync, clips, out_file, "wav")
            dl_name = "streamvault_khmer_mixed.wav"
        else:
            out_file = export_dir / f"{payload.export_type}_{export_id}.mp3"
            await asyncio.to_thread(mix_timeline_audio_sync, clips, out_file, "mp3")
            dl_name = f"streamvault_khmer_{payload.export_type}.mp3"
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Export failed: {exc}")

    EXPORT_INDEX[export_id] = (out_file, dl_name)
    return {
        "export_id": export_id,
        "download_url": f"/api/voice/download/{export_id}",
        "filename": dl_name,
    }


@router.get("/download/{export_id}")
async def download_export(export_id: str):
    item = EXPORT_INDEX.get(export_id)
    if not item or not item[0].exists():
        raise HTTPException(status_code=404, detail="Export file not found or expired.")
    file_path, dl_name = item
    media_type = "application/zip" if dl_name.endswith(".zip") else ("audio/wav" if dl_name.endswith(".wav") else "audio/mpeg")
    return FileResponse(str(file_path), media_type=media_type, filename=dl_name)
