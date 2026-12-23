"""SRT subtitle parser preserving timestamps, order, IDs, and UTF-8 Unicode.

Supports Khmer, Chinese, English, multiline subtitles, and reports detailed
warnings without crashing.
"""

from __future__ import annotations

import re
from typing import Any

STRICT_TIMESTAMP_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})[,\.](\d{3})$")
RANGE_TIMESTAMP_RE = re.compile(
    r"^\s*(\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3})\s*[-–—]{1,2}>\s*(\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3})\s*$"
)
ARROW_LIKE_RE = re.compile(r"[-–—]{1,2}>")


def timestamp_to_ms(ts: str) -> int:
    """Parse HH:MM:SS,mmm or HH:MM:SS.mmm to milliseconds, validating bounds."""
    cleaned = (ts or "").strip().replace(".", ",")
    if "," not in cleaned:
        raise ValueError(f"Invalid timestamp '{ts}': missing milliseconds separator.")
    hms, ms_str = cleaned.split(",", 1)
    parts = hms.split(":")
    if len(parts) != 3:
        raise ValueError(f"Invalid timestamp '{ts}': expected HH:MM:SS,mmm.")
    if not all(p.isdigit() for p in parts) or not ms_str.isdigit():
        raise ValueError(f"Invalid timestamp '{ts}': non-numeric component.")
    h, m, s = int(parts[0]), int(parts[1]), int(parts[2])
    if m >= 60 or s >= 60:
        raise ValueError(f"Invalid timestamp '{ts}': minutes and seconds must be < 60.")
    ms = int(ms_str.ljust(3, "0")[:3])
    return ((h * 3600) + (m * 60) + s) * 1000 + ms


def ms_to_timestamp(ms: int) -> str:
    ms = max(0, int(ms))
    h = ms // 3_600_000
    ms %= 3_600_000
    m = ms // 60_000
    ms %= 60_000
    s = ms // 1_000
    rem = ms % 1_000
    return f"{h:02d}:{m:02d}:{s:02d},{rem:03d}"


def parse_srt(content: str) -> dict[str, Any]:
    """Parse SRT text into structured subtitle entries plus non-fatal warnings."""
    if not content or not content.strip():
        return {
            "subtitles": [],
            "warnings": ["SRT content is empty."],
            "count": 0,
            "total_duration_ms": 0,
            "overlap_count": 0,
            "empty_count": 0,
        }

    normalized = content.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    blocks = re.split(r"\n[ \t]*\n+", normalized.strip())

    subtitles: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen_ids: set[int] = set()
    prev_end_ms = 0
    prev_id: int | None = None
    overlap_count = 0
    empty_count = 0

    for block_idx, block in enumerate(blocks, start=1):
        raw_lines = block.split("\n")
        non_empty_lines = [ln for ln in raw_lines if ln.strip() != ""]
        if not non_empty_lines:
            continue

        ts_line_idx = -1
        for i, ln in enumerate(non_empty_lines[:3]):
            if RANGE_TIMESTAMP_RE.match(ln):
                ts_line_idx = i
                break

        if ts_line_idx == -1:
            if any(ARROW_LIKE_RE.search(ln) for ln in non_empty_lines[:3]):
                warnings.append(f"Block {block_idx}: Invalid timestamp format; skipped.")
            else:
                warnings.append(f"Block {block_idx}: Missing SRT timestamp line; skipped.")
            continue

        sub_id = block_idx
        if ts_line_idx > 0 and non_empty_lines[0].strip().isdigit():
            sub_id = int(non_empty_lines[0].strip())
        elif ts_line_idx == 0:
            warnings.append(f"Block {block_idx}: Missing numeric subtitle ID; assigned #{sub_id}.")

        if sub_id in seen_ids:
            warnings.append(
                f"Subtitle #{sub_id}: Duplicate subtitle ID detected (block {block_idx})."
            )
        seen_ids.add(sub_id)

        m = RANGE_TIMESTAMP_RE.match(non_empty_lines[ts_line_idx])
        assert m is not None
        start_raw, end_raw = m.group(1), m.group(2)

        try:
            start_ms = timestamp_to_ms(start_raw)
            end_ms = timestamp_to_ms(end_raw)
        except ValueError as exc:
            warnings.append(f"Subtitle #{sub_id}: {exc}; skipped.")
            continue

        if end_ms < start_ms:
            warnings.append(
                f"Subtitle #{sub_id}: Invalid range — end time ({end_raw}) is before start time ({start_raw})."
            )
        elif end_ms == start_ms:
            warnings.append(f"Subtitle #{sub_id}: Zero-duration timestamp ({start_raw}).")

        if prev_id is not None and start_ms < prev_end_ms:
            overlap_count += 1
            warnings.append(
                f"Subtitle #{sub_id}: Overlaps with previous subtitle #{prev_id} "
                f"(starts {ms_to_timestamp(start_ms)} before {ms_to_timestamp(prev_end_ms)})."
            )
        prev_end_ms = max(prev_end_ms, end_ms)
        prev_id = sub_id

        text_lines = non_empty_lines[ts_line_idx + 1 :]
        original_text = "\n".join(ln.rstrip() for ln in text_lines).strip()
        if not original_text:
            empty_count += 1
            warnings.append(f"Subtitle #{sub_id}: Empty subtitle text.")

        subtitles.append(
            {
                "id": sub_id,
                "start_time": ms_to_timestamp(start_ms),
                "end_time": ms_to_timestamp(end_ms),
                "start_ms": start_ms,
                "end_ms": end_ms,
                "duration_ms": max(0, end_ms - start_ms),
                "original_text": original_text,
                "subtitle_text": original_text,
                "character_id": "UNKNOWN",
                "character_name": "UNKNOWN",
                "gender": "unknown",
                "assigned_voice": None,
                "confidence": None,
                "status": "pending" if original_text else "empty",
                "error": None,
                "audio_id": None,
                "audio_duration_ms": None,
                "overflow_warning": False,
                "overlap_warning": False,
            }
        )

    total_duration_ms = max((s["end_ms"] for s in subtitles), default=0)
    return {
        "subtitles": subtitles,
        "warnings": warnings,
        "count": len(subtitles),
        "total_duration_ms": total_duration_ms,
        "overlap_count": overlap_count,
        "empty_count": empty_count,
    }


def format_srt_for_gemini(subtitles: list[dict[str, Any]]) -> str:
    """Serialize parsed subtitles cleanly in standard SRT format for copying into Gemini."""
    blocks: list[str] = []
    for sub in subtitles:
        text = (sub.get("original_text") or sub.get("subtitle_text") or "").strip()
        blocks.append(f"{sub['id']}\n{sub['start_time']} --> {sub['end_time']}\n{text}")
    return "\n\n".join(blocks)


def recompute_overlap_warnings(subtitles: list[dict[str, Any]]) -> None:
    """Flag audio overflow and overlap warnings without shifting original timestamps."""
    ordered = sorted(subtitles, key=lambda s: (int(s.get("start_ms", 0)), int(s.get("id", 0))))
    for idx, sub in enumerate(ordered):
        audio_dur = sub.get("audio_duration_ms")
        sub_dur = max(0, int(sub.get("duration_ms", 0)))
        if audio_dur is None:
            sub["overflow_warning"] = False
            sub["overlap_warning"] = False
            continue
        sub["overflow_warning"] = bool(sub_dur > 0 and audio_dur > sub_dur)
        next_overlap = False
        if idx + 1 < len(ordered):
            next_start = int(ordered[idx + 1].get("start_ms", 0))
            audio_end = int(sub.get("start_ms", 0)) + int(audio_dur)
            next_overlap = audio_end > next_start
        sub["overlap_warning"] = next_overlap
