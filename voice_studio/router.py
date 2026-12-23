"""FastAPI router for StreamVault V2 — AI Voice Studio (Khmer Audio-Only)."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .audio_engine import (
    generate_clip,
    mix_timeline_audio_sync,
    package_individual_clips_zip,
    validate_rate,
    validate_volume,
)
from .character_memory import CharacterMemory
from .file_manager import (
    FileValidationError,
    cleanup_expired_files,
    get_session_dir,
    safe_child_path,
    validate_session_id,
    validate_srt_upload,
)
from .gemini_json_validator import validate_gemini_analysis_json
from .gemini_prompt import build_gemini_analysis_prompt
from .job_manager import DuplicateJobError, job_manager
from .srt_parser import (
    format_srt_for_gemini,
    ms_to_timestamp,
    parse_srt,
    recompute_overlap_warnings,
    timestamp_to_ms,
)
from .tts_adapters import (
    FEMALE_VOICE_ID,
    MALE_VOICE_ID,
    TTSSynthesisError,
    TTSUnavailableError,
    default_voice_for_gender,
    normalize_voice_id,
    tts_manager,
)

router = APIRouter(prefix="/api/voice", tags=["AI Voice Studio"])

# Ephemeral in-memory registries paired with temporary disk storage
SESSIONS: dict[str, dict[str, Any]] = {}
AUDIO_INDEX: dict[str, Path] = {}


def _get_session(session_id: str) -> dict[str, Any]:
    cleanup_expired_files()
    try:
        sid = validate_session_id(session_id)
    except FileValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    sess = SESSIONS.get(sid)
    if not sess:
        sess_dir = get_session_dir(sid)
        sess = {
            "session_id": sid,
            "dir": sess_dir,
            "subtitles": [],
            "total_duration_ms": 0,
            "memory": CharacterMemory(),
            "cache": {},
            "last_job_id": None,
            "last_analysis_summary": None,
        }
        SESSIONS[sid] = sess
    else:
        # Ensure directory still exists if TTL cleaned it earlier
        sess["dir"] = get_session_dir(sid)
    return sess


def _recompute_total_duration(sess: dict[str, Any]) -> int:
    total = max((int(s.get("end_ms", 0)) for s in sess["subtitles"]), default=0)
    sess["total_duration_ms"] = total
    return total


def _apply_parsed_srt(sess: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any]:
    sess["subtitles"] = parsed["subtitles"]
    sess["total_duration_ms"] = parsed.get("total_duration_ms", 0)
    sess["memory"].reset()
    sess["last_analysis_summary"] = None
    return {
        **parsed,
        "characters": sess["memory"].as_list(),
        "srt_for_gemini": format_srt_for_gemini(sess["subtitles"]),
    }


def _collect_export_clips(sess: dict[str, Any], gender_filter: str | None = None) -> list[dict[str, Any]]:
    clips: list[dict[str, Any]] = []
    for sub in sess["subtitles"]:
        aid = sub.get("audio_id")
        if not aid:
            continue
        clip_path = AUDIO_INDEX.get(aid)
        if not clip_path or not clip_path.exists() or clip_path.stat().st_size == 0:
            continue
        if gender_filter and sub.get("gender") != gender_filter:
            continue
        clips.append({**sub, "path": clip_path})
    return clips


# --- Request Schemas ---

class SrtParseRequest(BaseModel):
    session_id: str = Field(..., min_length=4, max_length=64)
    srt_text: str = Field(..., min_length=1, max_length=2_000_000)


class GeminiPromptRequest(BaseModel):
    session_id: str = Field(..., min_length=4, max_length=64)
    include_srt: bool = Field(default=False)


class ImportAnalysisRequest(BaseModel):
    session_id: str = Field(..., min_length=4, max_length=64)
    analysis_json: str = Field(..., min_length=1, max_length=2_000_000)


class CharacterUpdateRequest(BaseModel):
    session_id: str = Field(..., min_length=4, max_length=64)
    character_name: Optional[str] = Field(default=None, max_length=120)
    gender: Optional[str] = None
    assigned_voice: Optional[str] = None
    description: Optional[str] = Field(default=None, max_length=500)


class MergeCharactersRequest(BaseModel):
    session_id: str = Field(..., min_length=4, max_length=64)
    source_id: str = Field(..., min_length=1, max_length=40)
    target_id: str = Field(..., min_length=1, max_length=40)


class SplitCharacterRequest(BaseModel):
    session_id: str = Field(..., min_length=4, max_length=64)
    subtitle_ids: list[int]
    new_gender: str = Field(default="unknown")
    new_name: Optional[str] = Field(default=None, max_length=120)
    new_voice: Optional[str] = None
    description: str = Field(default="", max_length=500)


class SubtitleUpdateRequest(BaseModel):
    session_id: str = Field(..., min_length=4, max_length=64)
    subtitle_text: Optional[str] = Field(default=None, max_length=5000)
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    character_id: Optional[str] = Field(default=None, max_length=40)
    gender: Optional[str] = None
    assigned_voice: Optional[str] = None


class TestTTSRequest(BaseModel):
    voice_id: str
    text: str = Field(default="សួស្តី! នេះជាការសាកល្បងសំឡេងខ្មែរ។", min_length=1, max_length=400)
    rate: str = Field(default="+0%")
    volume: str = Field(default="+0%")


class GenerateRequest(BaseModel):
    session_id: str = Field(..., min_length=4, max_length=64)
    mode: str = Field(default="all")  # all | male | female | selected | retry
    subtitle_ids: list[int] = Field(default_factory=list)
    rate: str = Field(default="+0%")
    volume: str = Field(default="+0%")


class GenerateSelectedRequest(BaseModel):
    session_id: str = Field(..., min_length=4, max_length=64)
    subtitle_ids: list[int] = Field(..., min_length=1)
    rate: str = Field(default="+0%")
    volume: str = Field(default="+0%")


# --- Voices ---

@router.get("/voices")
async def list_voices() -> dict[str, Any]:
    """Return strictly the two permitted Khmer neural voices (Piseth & Sreymom)."""
    return {"voices": tts_manager.list_voices()}


@router.post("/test-tts")
async def test_tts(payload: TestTTSRequest) -> dict[str, Any]:
    """Synthesize a short sample strictly with Piseth or Sreymom."""
    try:
        adapter = tts_manager.get_adapter(payload.voice_id)
        safe_rate = validate_rate(payload.rate)
        safe_volume = validate_volume(payload.volume)
    except (TTSUnavailableError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    cleanup_expired_files()
    preview_dir = get_session_dir("_previews")
    audio_id = f"prev_{uuid.uuid4().hex[:12]}"
    out_path = safe_child_path(preview_dir, f"{audio_id}.mp3")

    try:
        dur_ms = await generate_clip(
            text=payload.text,
            voice_id=adapter.voice_id,
            out_mp3=out_path,
            rate=safe_rate,
            volume=safe_volume,
        )
    except TTSSynthesisError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Failed to generate voice sample. Please retry.",
        )

    AUDIO_INDEX[audio_id] = out_path
    return {
        "audio_id": audio_id,
        "voice_id": adapter.voice_id,
        "display_name": adapter.display_name,
        "duration_ms": dur_ms,
        "url": f"/api/voice/audio/{audio_id}",
    }


# --- SRT Import & Parse ---

@router.post("/upload-srt")
async def upload_srt(
    session_id: str = Form(...),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    """Upload a UTF-8 .srt file (supports Khmer, Chinese, and English)."""
    sess = _get_session(session_id)
    try:
        raw_bytes = await file.read()
        srt_text = validate_srt_upload(file.filename, raw_bytes)
    except FileValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        await file.close()

    parsed = parse_srt(srt_text)
    result = _apply_parsed_srt(sess, parsed)
    result["filename"] = Path(file.filename or "subtitles.srt").name
    result["raw_srt"] = srt_text
    return result


@router.post("/parse-srt")
async def parse_srt_endpoint(payload: SrtParseRequest) -> dict[str, Any]:
    """Parse pasted SRT subtitle text preserving original IDs and timestamps."""
    sess = _get_session(payload.session_id)
    parsed = parse_srt(payload.srt_text)
    return _apply_parsed_srt(sess, parsed)


# --- Manual Gemini Prompt & JSON Import ---

@router.post("/gemini-prompt")
async def generate_gemini_prompt(payload: GeminiPromptRequest) -> dict[str, Any]:
    """Generate the copy-paste prompt for manual use on https://gemini.google.com/."""
    sess = _get_session(payload.session_id)
    subs = sess["subtitles"]
    return {
        "gemini_url": "https://gemini.google.com/",
        "prompt": build_gemini_analysis_prompt(subs, include_srt=payload.include_srt),
        "srt_for_gemini": format_srt_for_gemini(subs) if subs else "",
        "subtitle_count": len(subs),
    }


@router.post("/import-analysis")
async def import_gemini_analysis(payload: ImportAnalysisRequest) -> dict[str, Any]:
    """Validate JSON pasted manually from Gemini and map it to imported SRT subtitles."""
    sess = _get_session(payload.session_id)
    if not sess["subtitles"]:
        raise HTTPException(
            status_code=400,
            detail="Please import or parse an SRT subtitle file before importing Gemini analysis.",
        )

    validation = validate_gemini_analysis_json(payload.analysis_json, sess["subtitles"])
    if not validation["valid"]:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Gemini JSON validation failed.",
                "errors": validation["errors"],
                "warnings": validation["warnings"],
            },
        )

    memory: CharacterMemory = sess["memory"]
    memory.load_characters(validation["characters"])

    assign_map = {a["subtitle_id"]: a for a in validation["subtitle_assignments"]}
    for sub in sess["subtitles"]:
        assignment = assign_map.get(int(sub["id"]))
        if assignment:
            cid = assignment["character_id"]
            sub["character_id"] = cid
            sub["confidence"] = assignment["confidence"]
            if cid == "UNKNOWN":
                sub["character_name"] = "UNKNOWN"
                sub["gender"] = "unknown"
                sub["assigned_voice"] = None
            else:
                char = memory.characters.get(cid)
                if char:
                    sub["character_name"] = char["character_name"]
                    sub["gender"] = char["gender"]
                    sub["assigned_voice"] = char["assigned_voice"]
        else:
            # Never auto-guess unmatched lines
            sub["character_id"] = "UNKNOWN"
            sub["character_name"] = "UNKNOWN"
            sub["gender"] = "unknown"
            sub["assigned_voice"] = None
            sub["confidence"] = None

    memory.apply_to_subtitles(sess["subtitles"])
    sess["last_analysis_summary"] = validation["summary"]

    return {
        "valid": True,
        "warnings": validation["warnings"],
        "summary": validation["summary"],
        "characters": memory.as_list(),
        "subtitles": sess["subtitles"],
    }


# --- Character Memory ---

@router.get("/characters")
async def get_characters(session_id: str = Query(..., min_length=4, max_length=64)) -> dict[str, Any]:
    sess = _get_session(session_id)
    memory: CharacterMemory = sess["memory"]
    memory.recompute_counts(sess["subtitles"])
    return {
        "characters": memory.as_list(),
        "unknown_count": sum(1 for s in sess["subtitles"] if s.get("character_id") == "UNKNOWN"),
    }


@router.put("/characters/{character_id}")
async def update_character_endpoint(character_id: str, payload: CharacterUpdateRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    memory: CharacterMemory = sess["memory"]
    try:
        char = memory.update_character(
            character_id,
            character_name=payload.character_name,
            gender=payload.gender,
            assigned_voice=payload.assigned_voice,
            description=payload.description,
        )
    except (TTSUnavailableError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # Propagate consistently to every subtitle owned by this character
    for sub in sess["subtitles"]:
        if sub.get("character_id") == char["character_id"]:
            sub["character_name"] = char["character_name"]
            sub["gender"] = char["gender"]
            sub["assigned_voice"] = char["assigned_voice"]

    memory.recompute_counts(sess["subtitles"])
    return {
        "character": char,
        "characters": memory.as_list(),
        "subtitles": sess["subtitles"],
    }


@router.post("/characters/merge")
async def merge_characters_endpoint(payload: MergeCharactersRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    memory: CharacterMemory = sess["memory"]
    try:
        sess["subtitles"] = memory.merge_characters(
            payload.source_id,
            payload.target_id,
            sess["subtitles"],
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return {
        "characters": memory.as_list(),
        "subtitles": sess["subtitles"],
    }


@router.post("/characters/split")
async def split_character_endpoint(payload: SplitCharacterRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    memory: CharacterMemory = sess["memory"]
    try:
        new_id, subs = memory.split_character(
            subtitle_ids=payload.subtitle_ids,
            new_gender=payload.new_gender,
            subtitles=sess["subtitles"],
            new_name=payload.new_name,
            new_voice=payload.new_voice,
            description=payload.description,
        )
    except (TTSUnavailableError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    sess["subtitles"] = subs
    return {
        "new_character_id": new_id,
        "characters": memory.as_list(),
        "subtitles": sess["subtitles"],
    }


# --- Subtitle Editing ---

@router.put("/subtitles/{subtitle_id}")
async def update_subtitle_endpoint(subtitle_id: int, payload: SubtitleUpdateRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    memory: CharacterMemory = sess["memory"]
    target = next((s for s in sess["subtitles"] if int(s["id"]) == subtitle_id), None)
    if not target:
        raise HTTPException(status_code=404, detail=f"Subtitle #{subtitle_id} not found.")

    if payload.subtitle_text is not None:
        cleaned = payload.subtitle_text.strip()
        target["subtitle_text"] = cleaned
        if not cleaned:
            target["status"] = "empty"
        elif target.get("status") == "empty":
            target["status"] = "pending"

    if payload.start_time is not None or payload.end_time is not None:
        try:
            new_start_ms = timestamp_to_ms(payload.start_time) if payload.start_time is not None else target["start_ms"]
            new_end_ms = timestamp_to_ms(payload.end_time) if payload.end_time is not None else target["end_ms"]
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if new_end_ms < new_start_ms:
            raise HTTPException(status_code=400, detail="End time cannot be before start time.")
        target["start_ms"] = new_start_ms
        target["end_ms"] = new_end_ms
        target["start_time"] = ms_to_timestamp(new_start_ms)
        target["end_time"] = ms_to_timestamp(new_end_ms)
        target["duration_ms"] = max(0, new_end_ms - new_start_ms)
        _recompute_total_duration(sess)
        recompute_overlap_warnings(sess["subtitles"])

    # Character / gender / voice updates preserving strict consistency
    new_cid = payload.character_id.strip() if payload.character_id is not None else None
    if new_cid is not None:
        if not new_cid or new_cid.upper() == "UNKNOWN":
            target["character_id"] = "UNKNOWN"
            target["character_name"] = "UNKNOWN"
            target["gender"] = "unknown"
            target["assigned_voice"] = None
        else:
            if new_cid in memory.characters:
                char = memory.characters[new_cid]
                target["character_id"] = char["character_id"]
                target["character_name"] = char["character_name"]
                target["gender"] = char["gender"]
                target["assigned_voice"] = char["assigned_voice"]
            else:
                try:
                    voice = normalize_voice_id(payload.assigned_voice) if payload.assigned_voice else default_voice_for_gender(payload.gender)
                    char = memory.ensure_character(
                        new_cid,
                        gender=payload.gender or "unknown",
                        assigned_voice=voice,
                    )
                except (TTSUnavailableError, ValueError) as exc:
                    raise HTTPException(status_code=400, detail=str(exc))
                target["character_id"] = char["character_id"]
                target["character_name"] = char["character_name"]
                target["gender"] = char["gender"]
                target["assigned_voice"] = char["assigned_voice"]

    if payload.gender is not None or payload.assigned_voice is not None:
        try:
            validated_voice = None
            if payload.assigned_voice is not None:
                validated_voice = None if payload.assigned_voice.strip() == "" else normalize_voice_id(payload.assigned_voice)
        except TTSUnavailableError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        if target["character_id"] != "UNKNOWN":
            try:
                char = memory.update_character(
                    target["character_id"],
                    gender=payload.gender,
                    assigned_voice=validated_voice if payload.assigned_voice is not None else None,
                )
            except (TTSUnavailableError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            for sub in sess["subtitles"]:
                if sub.get("character_id") == char["character_id"]:
                    sub["character_name"] = char["character_name"]
                    sub["gender"] = char["gender"]
                    sub["assigned_voice"] = char["assigned_voice"]
        else:
            if payload.gender is not None:
                g = payload.gender.strip().lower()
                if g not in ("male", "female", "unknown"):
                    raise HTTPException(status_code=400, detail=f"Invalid gender '{payload.gender}'.")
                target["gender"] = g
                if payload.assigned_voice is None:
                    target["assigned_voice"] = default_voice_for_gender(g)
            if payload.assigned_voice is not None:
                target["assigned_voice"] = validated_voice

    memory.recompute_counts(sess["subtitles"])
    return {
        "subtitle": target,
        "characters": memory.as_list(),
        "subtitles": sess["subtitles"],
        "total_duration_ms": sess["total_duration_ms"],
    }


# --- Generation & Jobs ---

def _select_target_ids(subs: list[dict[str, Any]], mode: str, explicit_ids: list[int]) -> list[int]:
    if mode == "male":
        return [int(s["id"]) for s in subs if s.get("gender") == "male"]
    if mode == "female":
        return [int(s["id"]) for s in subs if s.get("gender") == "female"]
    if mode == "selected":
        id_set = {int(i) for i in explicit_ids}
        return [int(s["id"]) for s in subs if int(s["id"]) in id_set]
    if mode == "retry":
        return [int(s["id"]) for s in subs if s.get("status") == "failed"]
    if mode == "all":
        return [int(s["id"]) for s in subs]
    raise ValueError(f"Unsupported generation mode '{mode}'.")


@router.post("/generate")
async def start_generation(payload: GenerateRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    if not sess["subtitles"]:
        raise HTTPException(status_code=400, detail="No subtitles imported yet.")

    try:
        target_ids = _select_target_ids(sess["subtitles"], payload.mode, payload.subtitle_ids)
        job = job_manager.start_job(
            sess=sess,
            audio_index=AUDIO_INDEX,
            mode=payload.mode,
            target_ids=target_ids,
            rate=payload.rate,
            volume=payload.volume,
        )
    except DuplicateJobError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    sess["last_job_id"] = job["job_id"]
    return job_manager.public_job_snapshot(job)


@router.post("/generate-selected")
async def start_generation_selected(payload: GenerateSelectedRequest) -> dict[str, Any]:
    sess = _get_session(payload.session_id)
    if not sess["subtitles"]:
        raise HTTPException(status_code=400, detail="No subtitles imported yet.")

    try:
        target_ids = _select_target_ids(sess["subtitles"], "selected", payload.subtitle_ids)
        job = job_manager.start_job(
            sess=sess,
            audio_index=AUDIO_INDEX,
            mode="selected",
            target_ids=target_ids,
            rate=payload.rate,
            volume=payload.volume,
        )
    except DuplicateJobError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    sess["last_job_id"] = job["job_id"]
    return job_manager.public_job_snapshot(job)


@router.get("/jobs/{job_id}")
async def get_job_status(job_id: str) -> dict[str, Any]:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found or expired.")
    sess = _get_session(job["session_id"])
    return {
        **job_manager.public_job_snapshot(job),
        "subtitles": sess["subtitles"],
        "characters": sess["memory"].as_list(),
    }


@router.post("/jobs/{job_id}/pause")
async def pause_job(job_id: str) -> dict[str, Any]:
    job = job_manager.pause(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job_manager.public_job_snapshot(job)


@router.post("/jobs/{job_id}/resume")
async def resume_job(job_id: str) -> dict[str, Any]:
    job = job_manager.resume(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job_manager.public_job_snapshot(job)


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str) -> dict[str, Any]:
    job = job_manager.cancel(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job_manager.public_job_snapshot(job)


@router.post("/jobs/{job_id}/retry")
async def retry_job_failed(job_id: str) -> dict[str, Any]:
    prev_job = job_manager.get_job(job_id)
    if not prev_job:
        raise HTTPException(status_code=404, detail="Job not found.")
    sess = _get_session(prev_job["session_id"])
    failed_ids = [int(s["id"]) for s in sess["subtitles"] if s.get("status") == "failed"]
    if not failed_ids:
        raise HTTPException(status_code=400, detail="No failed subtitles left to retry.")

    try:
        new_job = job_manager.start_job(
            sess=sess,
            audio_index=AUDIO_INDEX,
            mode="retry",
            target_ids=failed_ids,
            rate=prev_job.get("rate", "+0%"),
            volume=prev_job.get("volume", "+0%"),
        )
    except DuplicateJobError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    sess["last_job_id"] = new_job["job_id"]
    return job_manager.public_job_snapshot(new_job)


# --- Audio Clip Streaming & Exports (Audio-Only) ---

@router.get("/audio/{audio_id}")
async def get_audio_clip(audio_id: str):
    path = AUDIO_INDEX.get(audio_id)
    if not path or not path.exists():
        raise HTTPException(status_code=404, detail="Audio clip not found or expired.")
    return FileResponse(str(path), media_type="audio/mpeg", headers={"Cache-Control": "no-store"})


@router.get("/clips/{session_id}/{subtitle_id}")
async def download_individual_clip(session_id: str, subtitle_id: int):
    sess = _get_session(session_id)
    sub = next((s for s in sess["subtitles"] if int(s["id"]) == subtitle_id), None)
    if not sub or not sub.get("audio_id"):
        raise HTTPException(status_code=404, detail="Generated audio clip not found for this subtitle.")
    clip_path = AUDIO_INDEX.get(sub["audio_id"])
    if not clip_path or not clip_path.exists():
        raise HTTPException(status_code=404, detail="Audio clip expired. Please regenerate.")
    voice_tag = "Piseth" if sub.get("assigned_voice") == MALE_VOICE_ID else (
        "Sreymom" if sub.get("assigned_voice") == FEMALE_VOICE_ID else "audio"
    )
    filename = f"sub_{subtitle_id:04d}_{voice_tag}.mp3"
    return FileResponse(
        str(clip_path),
        media_type="audio/mpeg",
        filename=filename,
        headers={"Cache-Control": "no-store"},
    )


async def _export_for_job(
    job_id: str,
    export_kind: str,
    include_silence: bool = True,
    output_format: str = "mp3",
):
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found or expired.")
    sess = _get_session(job["session_id"])

    gender_filter = None
    if export_kind == "male":
        gender_filter = "male"
    elif export_kind == "female":
        gender_filter = "female"

    clips = _collect_export_clips(sess, gender_filter=gender_filter)
    if not clips:
        raise HTTPException(
            status_code=400,
            detail="No generated audio clips available for this export.",
        )

    export_dir = safe_child_path(sess["dir"], "exports")
    export_dir.mkdir(parents=True, exist_ok=True)
    export_id = uuid.uuid4().hex[:10]

    try:
        if export_kind == "zip":
            out_file = safe_child_path(export_dir, f"clips_{export_id}.zip")
            await asyncio.to_thread(package_individual_clips_zip, clips, out_file)
            return FileResponse(
                str(out_file),
                media_type="application/zip",
                filename="streamvault_khmer_clips.zip",
                headers={"Cache-Control": "no-store"},
            )

        fmt = "wav" if export_kind == "wav" or output_format == "wav" else "mp3"
        out_file = safe_child_path(export_dir, f"{export_kind}_{export_id}.{fmt}")
        await asyncio.to_thread(
            mix_timeline_audio_sync,
            clips,
            out_file,
            fmt,
            include_silence,
            sess.get("total_duration_ms") or None,
        )
        media_type = "audio/wav" if fmt == "wav" else "audio/mpeg"
        dl_name = f"streamvault_khmer_{export_kind}.{fmt}"
        return FileResponse(
            str(out_file),
            media_type=media_type,
            filename=dl_name,
            headers={"Cache-Control": "no-store"},
        )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Audio export failed while processing with FFmpeg. Please retry.",
        )


@router.get("/export/{job_id}/wav")
async def export_wav(job_id: str, include_silence: bool = Query(default=True)):
    return await _export_for_job(job_id, "wav", include_silence=include_silence, output_format="wav")


@router.get("/export/{job_id}/mp3")
async def export_mp3(job_id: str, include_silence: bool = Query(default=True)):
    return await _export_for_job(job_id, "mp3", include_silence=include_silence, output_format="mp3")


@router.get("/export/{job_id}/zip")
async def export_zip(job_id: str):
    return await _export_for_job(job_id, "zip")


@router.get("/export/{job_id}/male")
async def export_male(
    job_id: str,
    include_silence: bool = Query(default=True),
    format: str = Query(default="mp3"),
):
    fmt = "wav" if format.lower() == "wav" else "mp3"
    return await _export_for_job(job_id, "male", include_silence=include_silence, output_format=fmt)


@router.get("/export/{job_id}/female")
async def export_female(
    job_id: str,
    include_silence: bool = Query(default=True),
    format: str = Query(default="mp3"),
):
    fmt = "wav" if format.lower() == "wav" else "mp3"
    return await _export_for_job(job_id, "female", include_silence=include_silence, output_format=fmt)
