"""Strict validator for JSON copied manually from gemini.google.com."""

from __future__ import annotations

import json
import re
from typing import Any

from .tts_adapters import (
    FEMALE_VOICE_ID,
    MALE_VOICE_ID,
    TTSUnavailableError,
    default_voice_for_gender,
    normalize_voice_id,
)

FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
CHAR_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
LEGACY_CONFIDENCE_MAP = {
    "high": 0.9,
    "medium": 0.7,
    "low": 0.4,
    "unknown": 0.0,
}


def _strip_code_fences(raw_text: str) -> str:
    text = (raw_text or "").strip().lstrip("\ufeff")
    if text.startswith("```"):
        text = FENCE_RE.sub("", text).strip()
    return text


def _normalize_confidence(value: Any, label: str, warnings: list[str]) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        warnings.append(f"{label}: invalid boolean confidence; set to null.")
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if num > 1.0 and num <= 100.0:
            warnings.append(f"{label}: confidence {num} normalized from percentage to {num / 100.0:.2f}.")
            return round(num / 100.0, 4)
        if num < 0.0 or num > 1.0:
            clamped = max(0.0, min(1.0, num))
            warnings.append(f"{label}: confidence {num} out of 0..1 range; clamped to {clamped:.2f}.")
            return round(clamped, 4)
        return round(num, 4)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in LEGACY_CONFIDENCE_MAP:
            return LEGACY_CONFIDENCE_MAP[low]
        try:
            return _normalize_confidence(float(low), label, warnings)
        except ValueError:
            warnings.append(f"{label}: unrecognized confidence '{value}'; set to null.")
            return None
    return None


def validate_gemini_analysis_json(
    raw_json: str,
    existing_subtitles: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Parse and validate Gemini manual analysis JSON against the strict two-voice schema."""
    errors: list[str] = []
    warnings: list[str] = []

    cleaned = _strip_code_fences(raw_json)
    if not cleaned:
        return {
            "valid": False,
            "errors": ["Gemini Analysis JSON input is empty. Paste the JSON returned by Gemini."],
            "warnings": [],
            "characters": [],
            "subtitle_assignments": [],
            "summary": {},
        }

    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        return {
            "valid": False,
            "errors": [f"Invalid JSON syntax at line {exc.lineno}, column {exc.colno}: {exc.msg}"],
            "warnings": [],
            "characters": [],
            "subtitle_assignments": [],
            "summary": {},
        }

    if not isinstance(payload, dict):
        return {
            "valid": False,
            "errors": ["Top-level JSON value must be an object with 'characters' and 'subtitle_assignments'."],
            "warnings": [],
            "characters": [],
            "subtitle_assignments": [],
            "summary": {},
        }

    raw_chars = payload.get("characters")
    raw_assignments = payload.get("subtitle_assignments")

    if not isinstance(raw_chars, list):
        errors.append("Missing or invalid 'characters' array.")
        raw_chars = []
    if not isinstance(raw_assignments, list):
        errors.append("Missing or invalid 'subtitle_assignments' array.")
        raw_assignments = []

    if errors:
        return {
            "valid": False,
            "errors": errors,
            "warnings": warnings,
            "characters": [],
            "subtitle_assignments": [],
            "summary": {},
        }

    normalized_chars: list[dict[str, Any]] = []
    char_ids: set[str] = set()

    for idx, c in enumerate(raw_chars, start=1):
        if not isinstance(c, dict):
            errors.append(f"characters[{idx}]: each entry must be an object.")
            continue

        cid = str(c.get("character_id") or "").strip()
        if not cid:
            errors.append(f"characters[{idx}]: missing 'character_id'.")
            continue
        if not CHAR_ID_RE.match(cid):
            errors.append(f"characters[{idx}]: invalid character_id '{cid}'. Use letters, numbers, '_', or '-'.")
            continue
        if cid.upper() == "UNKNOWN":
            warnings.append(f"characters[{idx}]: 'UNKNOWN' should not be defined as a regular character; skipped.")
            continue
        if cid in char_ids:
            errors.append(f"Duplicate character_id '{cid}' found in 'characters'.")
            continue
        char_ids.add(cid)

        gender = str(c.get("gender") or "unknown").strip().lower()
        if gender not in ("male", "female", "unknown"):
            warnings.append(f"Character {cid}: invalid gender '{gender}'; set to 'unknown'.")
            gender = "unknown"

        raw_voice = c.get("voice")
        assigned_voice: str | None = None
        if raw_voice is not None and str(raw_voice).strip() not in ("", "UNKNOWN", "unknown", "none", "None"):
            try:
                assigned_voice = normalize_voice_id(str(raw_voice))
            except TTSUnavailableError as exc:
                errors.append(f"Character {cid}: {exc}")
                continue
        else:
            assigned_voice = default_voice_for_gender(gender)

        # Keep gender and voice strictly aligned unless user manually overrides later
        if gender == "male" and assigned_voice is None:
            assigned_voice = MALE_VOICE_ID
        elif gender == "female" and assigned_voice is None:
            assigned_voice = FEMALE_VOICE_ID
        elif gender == "male" and assigned_voice == FEMALE_VOICE_ID:
            warnings.append(
                f"Character {cid}: gender is 'male' but voice was Sreymom; review before generating audio."
            )
        elif gender == "female" and assigned_voice == MALE_VOICE_ID:
            warnings.append(
                f"Character {cid}: gender is 'female' but voice was Piseth; review before generating audio."
            )

        char_name = str(c.get("character_name") or cid).strip()[:120]
        description = str(c.get("description") or "").strip()[:500]
        confidence = _normalize_confidence(c.get("confidence"), f"Character {cid}", warnings)

        normalized_chars.append(
            {
                "character_id": cid,
                "character_name": char_name or cid,
                "gender": gender,
                "description": description,
                "assigned_voice": assigned_voice,
                "voice": "Piseth" if assigned_voice == MALE_VOICE_ID else ("Sreymom" if assigned_voice == FEMALE_VOICE_ID else None),
                "confidence": confidence,
            }
        )

    srt_id_set = {int(s["id"]) for s in existing_subtitles} if existing_subtitles else None
    normalized_assignments: list[dict[str, Any]] = []
    seen_sub_ids: set[int] = set()
    unknown_count = 0
    low_conf_count = 0
    missing_char_refs: list[str] = []

    for idx, a in enumerate(raw_assignments, start=1):
        if not isinstance(a, dict):
            errors.append(f"subtitle_assignments[{idx}]: each entry must be an object.")
            continue

        raw_sid = a.get("subtitle_id")
        if raw_sid is None or isinstance(raw_sid, bool):
            errors.append(f"subtitle_assignments[{idx}]: missing 'subtitle_id'.")
            continue
        try:
            sub_id = int(raw_sid)
        except (ValueError, TypeError):
            errors.append(f"subtitle_assignments[{idx}]: invalid subtitle_id '{raw_sid}'.")
            continue

        if sub_id in seen_sub_ids:
            warnings.append(f"Duplicate subtitle assignment for subtitle_id {sub_id}; keeping first entry.")
            continue
        seen_sub_ids.add(sub_id)

        cid = str(a.get("character_id") or "UNKNOWN").strip() or "UNKNOWN"
        if cid.upper() == "UNKNOWN":
            cid = "UNKNOWN"
            unknown_count += 1
        elif cid not in char_ids:
            missing_char_refs.append(f"#{sub_id} -> '{cid}'")

        confidence = _normalize_confidence(a.get("confidence"), f"Subtitle #{sub_id}", warnings)
        if confidence is not None and confidence < 0.7:
            low_conf_count += 1

        normalized_assignments.append(
            {
                "subtitle_id": sub_id,
                "character_id": cid,
                "text": str(a.get("text") or ""),
                "confidence": confidence,
            }
        )

    if missing_char_refs:
        sample = ", ".join(missing_char_refs[:8])
        errors.append(
            f"Subtitle assignments reference undefined character_id(s): {sample}. "
            "Every non-UNKNOWN character_id must appear in 'characters'."
        )

    unmatched_srt_ids: list[int] = []
    extra_assignment_ids: list[int] = []
    if srt_id_set is not None:
        unmatched_srt_ids = sorted(srt_id_set - seen_sub_ids)
        extra_assignment_ids = sorted(seen_sub_ids - srt_id_set)
        if unmatched_srt_ids:
            sample = ", ".join(str(x) for x in unmatched_srt_ids[:10])
            warnings.append(
                f"{len(unmatched_srt_ids)} imported SRT line(s) had no Gemini assignment and were marked UNKNOWN: {sample}."
            )
        if extra_assignment_ids:
            sample = ", ".join(str(x) for x in extra_assignment_ids[:10])
            warnings.append(
                f"{len(extra_assignment_ids)} assignment(s) did not match any imported SRT ID and were ignored: {sample}."
            )

    if errors:
        return {
            "valid": False,
            "errors": errors,
            "warnings": warnings,
            "characters": [],
            "subtitle_assignments": [],
            "summary": {},
        }

    return {
        "valid": True,
        "errors": [],
        "warnings": warnings,
        "characters": normalized_chars,
        "subtitle_assignments": normalized_assignments,
        "summary": {
            "character_count": len(normalized_chars),
            "assignment_count": len(normalized_assignments),
            "unknown_count": unknown_count + len(unmatched_srt_ids),
            "low_confidence_count": low_conf_count,
            "unmatched_srt_count": len(unmatched_srt_ids),
            "extra_assignment_count": len(extra_assignment_ids),
        },
    }
