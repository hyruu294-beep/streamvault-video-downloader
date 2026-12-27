"""SRT parser and formatter supporting Khmer, Chinese, English, and mixed-language subtitles."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

TIMESTAMP_RE = re.compile(
    r"^\s*(\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3})"
)
HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass
class SubtitleItem:
    index: int
    start_time: str
    end_time: str
    start_ms: int
    end_ms: int
    text: str


def parse_timestamp_ms(ts: str) -> int:
    """Convert 'HH:MM:SS,mmm' or 'HH:MM:SS.mmm' to milliseconds."""
    cleaned = ts.strip().replace(".", ",")
    if "," in cleaned:
        hms, ms_str = cleaned.split(",", 1)
    else:
        hms, ms_str = cleaned, "000"
    parts = hms.split(":")
    if len(parts) != 3:
        raise ValueError(f"Invalid timestamp format: {ts}")
    hours = int(parts[0])
    minutes = int(parts[1])
    seconds = int(parts[2])
    ms = int(ms_str.ljust(3, "0")[:3])
    return ((hours * 3600) + (minutes * 60) + seconds) * 1000 + ms


def format_timestamp_srt(ms: int) -> str:
    """Format milliseconds as 'HH:MM:SS,mmm'."""
    ms = max(0, int(ms))
    hours = ms // 3_600_000
    rem = ms % 3_600_000
    minutes = rem // 60_000
    rem %= 60_000
    seconds = rem // 1000
    millis = rem % 1000
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def normalize_timestamp_str(ts: str) -> tuple[str, int]:
    """Normalize a timestamp string to 'HH:MM:SS,mmm' and return (formatted, ms)."""
    ms = parse_timestamp_ms(ts)
    return format_timestamp_srt(ms), ms


def parse_srt(raw_srt: str) -> list[SubtitleItem]:
    """Parse raw SRT content into a list of SubtitleItem objects."""
    if not raw_srt or not raw_srt.strip():
        return []

    # Strip UTF-8 BOM if present and normalize newlines
    content = raw_srt.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", content.strip())
    items: list[SubtitleItem] = []

    for block in blocks:
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue

        ts_line_idx = -1
        for i, line in enumerate(lines):
            if TIMESTAMP_RE.match(line):
                ts_line_idx = i
                break

        if ts_line_idx == -1:
            continue

        ts_match = TIMESTAMP_RE.match(lines[ts_line_idx])
        if not ts_match:
            continue

        start_raw, end_raw = ts_match.group(1), ts_match.group(2)
        try:
            start_str, start_ms = normalize_timestamp_str(start_raw)
            end_str, end_ms = normalize_timestamp_str(end_raw)
        except ValueError:
            continue

        if end_ms < start_ms:
            end_ms = start_ms
            end_str = start_str

        # Subtitle number
        sub_index = len(items) + 1
        if ts_line_idx > 0:
            num_candidate = lines[ts_line_idx - 1].strip()
            if num_candidate.isdigit():
                sub_index = int(num_candidate)

        text_lines = lines[ts_line_idx + 1 :]
        text = " ".join(text_lines).strip()
        text = HTML_TAG_RE.sub("", text).strip()
        if not text:
            continue

        items.append(
            SubtitleItem(
                index=sub_index,
                start_time=start_str,
                end_time=end_str,
                start_ms=start_ms,
                end_ms=end_ms,
                text=text,
            )
        )

    return items


def export_srt(subtitles: Iterable[dict]) -> str:
    """Export a list of subtitle dicts back to valid SRT format."""
    blocks: list[str] = []
    for i, sub in enumerate(subtitles, start=1):
        start_time = sub.get("start_time", "00:00:00,000")
        end_time = sub.get("end_time", "00:00:02,000")
        try:
            start_time, _ = normalize_timestamp_str(start_time)
            end_time, _ = normalize_timestamp_str(end_time)
        except ValueError:
            pass
        text = str(sub.get("text", "")).strip()
        blocks.append(f"{i}\n{start_time} --> {end_time}\n{text}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")
