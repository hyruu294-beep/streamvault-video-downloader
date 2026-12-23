"""SRT subtitle parser preserving timestamps, order, and UTF-8 (Khmer/Chinese/English)."""

from __future__ import annotations

import re
from typing import Any

TIMESTAMP_RE = re.compile(
    r"^\s*(\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3})\s*[-–—]{1,2}>\s*(\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3})"
)


def timestamp_to_ms(ts: str) -> int:
    ts = ts.strip().replace(".", ",")
    hms, ms_str = ts.split(",")
    parts = hms.split(":")
    h, m, s = int(parts[0]), int(parts[1]), int(parts[2])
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
    if not content or not content.strip():
        return {"subtitles": [], "warnings": ["SRT content is empty."], "count": 0}

    normalized = content.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    blocks = re.split(r"\n\s*\n+", normalized.strip())

    subtitles: list[dict[str, Any]] = []
    warnings: list[str] = []
    prev_end_ms = 0

    for idx, block in enumerate(blocks, start=1):
        lines = [ln for ln in block.split("\n") if ln.strip() != ""]
        if not lines:
            continue

        ts_line_idx = -1
        for i, ln in enumerate(lines[:3]):
            if TIMESTAMP_RE.match(ln):
                ts_line_idx = i
                break

        if ts_line_idx == -1:
            warnings.append(f"Block {idx}: Missing or invalid SRT timestamp; skipped.")
            continue

        sub_id = idx
        if ts_line_idx > 0 and lines[0].strip().isdigit():
            sub_id = int(lines[0].strip())

        m = TIMESTAMP_RE.match(lines[ts_line_idx])
        assert m is not None
        start_raw, end_raw = m.group(1), m.group(2)
        start_ms = timestamp_to_ms(start_raw)
        end_ms = timestamp_to_ms(end_raw)

        if end_ms < start_ms:
            warnings.append(f"Subtitle #{sub_id}: End time is before start time.")
        if start_ms < prev_end_ms:
            warnings.append(f"Subtitle #{sub_id}: Overlaps with previous subtitle.")
        prev_end_ms = max(prev_end_ms, end_ms)

        text_lines = lines[ts_line_idx + 1 :]
        original_text = "\n".join(text_lines).strip()
        if not original_text:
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
                "khmer_text": original_text,
                "character_id": "UNKNOWN",
                "gender": "unknown",
                "assigned_voice": "km-KH-SreymomNeural",
                "confidence": "unknown",
                "status": "pending",
                "audio_id": None,
                "audio_duration_ms": None,
                "overflow_warning": False,
            }
        )

    return {
        "subtitles": subtitles,
        "warnings": warnings,
        "count": len(subtitles),
    }
