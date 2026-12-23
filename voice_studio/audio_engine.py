"""Audio synthesis, chunking, silence validation, timeline synchronization, and FFmpeg export.

Audio-only studio — never exports or modifies video files.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from .tts_adapters import TTSSynthesisError, tts_manager

MAX_TTS_RETRIES = 3
RETRY_BACKOFF_SECONDS = (0.6, 1.4, 2.5)
SILENCE_DB_THRESHOLD = -60.0
ALLOWED_RATE_MIN = -25
ALLOWED_RATE_MAX = 25


def validate_rate(rate: str | None) -> str:
    """Validate conservative Edge TTS rate string (e.g. '-10%', '+0%', '+20%')."""
    raw = (rate or "+0%").strip()
    m = re.match(r"^([+-]?\d{1,2})%$", raw)
    if not m:
        raise ValueError(f"Invalid speech speed '{raw}'. Expected e.g. -10%, +0%, +20%.")
    val = int(m.group(1))
    if val < ALLOWED_RATE_MIN or val > ALLOWED_RATE_MAX:
        raise ValueError(
            f"Speech speed {val}% is outside natural safe bounds ({ALLOWED_RATE_MIN}% to +{ALLOWED_RATE_MAX}%)."
        )
    return f"{val:+d}%"


def validate_volume(volume: str | None) -> str:
    raw = (volume or "+0%").strip()
    m = re.match(r"^([+-]?\d{1,2})%$", raw)
    if not m:
        raise ValueError(f"Invalid volume '{raw}'. Expected e.g. -20%, +0%, +20%.")
    val = max(-50, min(50, int(m.group(1))))
    return f"{val:+d}%"


def get_audio_duration_ms(file_path: Path) -> int:
    """Return audio duration in milliseconds via ffprobe."""
    if not file_path.exists() or file_path.stat().st_size == 0:
        return 0
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                str(file_path),
            ],
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        data = json.loads(out.decode("utf-8"))
        dur_sec = float(data["format"]["duration"])
        return max(0, int(round(dur_sec * 1000)))
    except Exception:
        return 0


def check_not_silent_sync(file_path: Path) -> bool:
    """Verify via ffmpeg volumedetect that generated audio is not completely silent."""
    if not file_path.exists() or file_path.stat().st_size == 0:
        return False
    try:
        proc = subprocess.run(
            [
                "ffmpeg",
                "-i",
                str(file_path),
                "-af",
                "volumedetect",
                "-f",
                "null",
                "-",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=20,
        )
        stderr = proc.stderr.decode("utf-8", errors="ignore")
        m = re.search(r"max_volume:\s*([-\d.]+|inf|-inf)\s*dB", stderr)
        if not m:
            return get_audio_duration_ms(file_path) > 0
        val = m.group(1)
        if val in ("-inf", "inf"):
            return False
        return float(val) > SILENCE_DB_THRESHOLD
    except Exception:
        return get_audio_duration_ms(file_path) > 0


def split_long_text(text: str, max_chars: int = 260) -> list[str]:
    """Safely split long Khmer, Chinese, or English dialogue into ordered chunks."""
    clean = re.sub(r"[ \t]+", " ", (text or "").replace("\r\n", "\n")).strip()
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]

    # Split on natural sentence/clause boundaries without dropping delimiters
    delim_re = re.compile(r"(?<=[។៕.!?。！？;；\n])")
    segments = [seg.strip() for seg in delim_re.split(clean) if seg.strip()]

    chunks: list[str] = []
    current = ""

    def _flush() -> None:
        nonlocal current
        if current.strip():
            chunks.append(current.strip())
        current = ""

    for seg in segments:
        if len(seg) <= max_chars:
            candidate = f"{current} {seg}".strip() if current else seg
            if len(candidate) <= max_chars:
                current = candidate
            else:
                _flush()
                current = seg
            continue

        # Segment itself is longer than max_chars: split on commas/spaces safely
        _flush()
        sub_parts = [p.strip() for p in re.split(r"(?<=[,，、:\s])", seg) if p.strip()]
        buf = ""
        for sp in sub_parts:
            if len(sp) > max_chars:
                if buf:
                    chunks.append(buf.strip())
                    buf = ""
                for start in range(0, len(sp), max_chars):
                    piece = sp[start : start + max_chars].strip()
                    if piece:
                        chunks.append(piece)
            elif len(buf) + len(sp) + 1 <= max_chars:
                buf = f"{buf} {sp}".strip() if buf else sp
            else:
                if buf:
                    chunks.append(buf.strip())
                buf = sp
        if buf:
            chunks.append(buf.strip())

    _flush()
    return chunks or [clean]


async def _synthesize_with_retry(
    adapter,
    text: str,
    out_path: Path,
    rate: str,
    volume: str,
) -> None:
    """Retry transient Edge TTS failures strictly using the SAME voice adapter."""
    last_err: Exception | None = None
    for attempt in range(MAX_TTS_RETRIES):
        try:
            await adapter.synthesize(text, out_path, rate=rate, volume=volume)
            dur_ms = await asyncio.to_thread(get_audio_duration_ms, out_path)
            if dur_ms <= 0:
                raise TTSSynthesisError(
                    f"Generated audio for {adapter.display_name} had zero duration."
                )
            non_silent = await asyncio.to_thread(check_not_silent_sync, out_path)
            if not non_silent:
                raise TTSSynthesisError(
                    f"Generated audio for {adapter.display_name} was silent."
                )
            return
        except Exception as exc:
            last_err = exc
            out_path.unlink(missing_ok=True)
            if attempt + 1 < MAX_TTS_RETRIES:
                await asyncio.sleep(RETRY_BACKOFF_SECONDS[min(attempt, len(RETRY_BACKOFF_SECONDS) - 1)])

    raise TTSSynthesisError(
        f"Failed to synthesize with {adapter.display_name} ({adapter.voice_id}) "
        f"after {MAX_TTS_RETRIES} attempts: {last_err}"
    )


async def generate_clip(
    text: str,
    voice_id: str,
    out_mp3: Path,
    rate: str = "+0%",
    volume: str = "+0%",
) -> int:
    """Generate a single subtitle audio clip using strictly the specified voice.

    Splits long text safely, concatenates in order, avoids tail clipping,
    rejects empty/silent output, and returns duration in milliseconds.
    """
    safe_rate = validate_rate(rate)
    safe_volume = validate_volume(volume)
    adapter = tts_manager.get_adapter(voice_id)
    parts = split_long_text(text)
    if not parts:
        raise ValueError("Cannot generate audio for empty subtitle text.")

    out_mp3.parent.mkdir(parents=True, exist_ok=True)

    if len(parts) == 1:
        await _synthesize_with_retry(adapter, parts[0], out_mp3, safe_rate, safe_volume)
        return await asyncio.to_thread(get_audio_duration_ms, out_mp3)

    # Synthesize chunks in exact order and concatenate with a small tail pad
    part_files: list[Path] = []
    list_file = out_mp3.with_name(f"{out_mp3.stem}_list.txt")
    try:
        for idx, part in enumerate(parts):
            pf = out_mp3.with_name(f"{out_mp3.stem}_p{idx:03d}.mp3")
            await _synthesize_with_retry(adapter, part, pf, safe_rate, safe_volume)
            part_files.append(pf)

        escaped_lines = []
        for pf in part_files:
            escaped = pf.resolve().as_posix().replace("'", "'\\''")
            escaped_lines.append(f"file '{escaped}'")
        list_file.write_text("\n".join(escaped_lines), encoding="utf-8")

        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_file),
                "-af",
                "apad=pad_dur=0.06",
                "-c:a",
                "libmp3lame",
                "-q:a",
                "2",
                str(out_mp3),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
    finally:
        list_file.unlink(missing_ok=True)
        for pf in part_files:
            pf.unlink(missing_ok=True)

    dur_ms = await asyncio.to_thread(get_audio_duration_ms, out_mp3)
    if dur_ms <= 0 or not out_mp3.exists() or out_mp3.stat().st_size == 0:
        out_mp3.unlink(missing_ok=True)
        raise TTSSynthesisError(
            f"Combined audio clip for {adapter.display_name} was empty."
        )
    return dur_ms


def mix_timeline_audio_sync(
    clips: list[dict[str, Any]],
    out_path: Path,
    output_format: str = "mp3",
    include_silence: bool = True,
    total_timeline_ms: int | None = None,
) -> Path:
    """Mix generated clips onto an audio-only timeline via FFmpeg.

    - include_silence=True preserves original SRT start_ms timestamps and full timeline duration.
    - include_silence=False concatenates clips sequentially in subtitle order.
    Uses a temporary filter_complex_script file to support large subtitle counts safely.
    """
    valid_clips = sorted(
        [c for c in clips if c.get("path") and Path(c["path"]).exists() and Path(c["path"]).stat().st_size > 0],
        key=lambda c: (int(c.get("start_ms", 0)), int(c.get("id", 0))),
    )
    if not valid_clips:
        raise ValueError("No generated audio clips available to export.")

    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Deduplicate by subtitle ID so audio can never accidentally duplicate
    seen_ids: set[int] = set()
    unique_clips: list[dict[str, Any]] = []
    for c in valid_clips:
        sid = int(c.get("id", 0))
        if sid in seen_ids:
            continue
        seen_ids.add(sid)
        unique_clips.append(c)

    if not include_silence:
        # Sequential concatenation without silence gaps
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as lf:
            list_path = Path(lf.name)
            for c in unique_clips:
                esc = Path(c["path"]).resolve().as_posix().replace("'", "'\\''")
                lf.write(f"file '{esc}'\n")
        try:
            cmd = [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_path),
                "-af",
                "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,alimiter=limit=0.95:attack=5:release=50",
            ]
            if output_format == "wav":
                cmd.extend(["-c:a", "pcm_s16le", str(out_path)])
            else:
                cmd.extend(["-c:a", "libmp3lame", "-q:a", "2", str(out_path)])
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
            return out_path
        finally:
            list_path.unlink(missing_ok=True)

    # Synchronized timeline mode preserving exact original start_ms
    clip_max_end = max(
        int(c.get("start_ms", 0)) + max(int(c.get("audio_duration_ms") or get_audio_duration_ms(Path(c["path"]))), 100)
        for c in unique_clips
    )
    end_ms = max(clip_max_end, int(total_timeline_ms or 0))
    total_sec = max(1.0, (end_ms + 250) / 1000.0)

    cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={total_sec:.3f}"]
    filter_parts: list[str] = []
    mix_inputs = ["[0:a]"]

    for idx, clip in enumerate(unique_clips, start=1):
        cmd.extend(["-i", str(clip["path"])])
        delay_ms = max(0, int(clip.get("start_ms", 0)))
        filter_parts.append(
            f"[{idx}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
            f"adelay={delay_ms}|{delay_ms}[a{idx}]"
        )
        mix_inputs.append(f"[a{idx}]")

    filter_parts.append(
        f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:dropout_transition=0:normalize=0,"
        f"alimiter=limit=0.95:attack=5:release=50[out]"
    )
    filter_script_text = ";\n".join(filter_parts)

    with tempfile.NamedTemporaryFile("w", suffix=".ffscript", delete=False, encoding="utf-8") as sf:
        script_path = Path(sf.name)
        sf.write(filter_script_text)

    try:
        cmd.extend(["-filter_complex_script", str(script_path), "-map", "[out]"])
        if output_format == "wav":
            cmd.extend(["-c:a", "pcm_s16le", str(out_path)])
        else:
            cmd.extend(["-c:a", "libmp3lame", "-q:a", "2", str(out_path)])
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=240)
    finally:
        script_path.unlink(missing_ok=True)

    return out_path


def package_individual_clips_zip(clips: list[dict[str, Any]], zip_path: Path) -> Path:
    """Package individual generated subtitle clips plus a timing manifest into a ZIP."""
    valid_clips = sorted(
        [c for c in clips if c.get("path") and Path(c["path"]).exists() and Path(c["path"]).stat().st_size > 0],
        key=lambda c: (int(c.get("start_ms", 0)), int(c.get("id", 0))),
    )
    if not valid_clips:
        raise ValueError("No generated audio clips available to package.")

    zip_path.parent.mkdir(parents=True, exist_ok=True)
    seen_ids: set[int] = set()
    manifest: list[dict[str, Any]] = []

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for c in valid_clips:
            sid = int(c["id"])
            if sid in seen_ids:
                continue
            seen_ids.add(sid)
            p = Path(c["path"])
            cid_safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(c.get("character_id") or "UNKNOWN"))
            gender_safe = re.sub(r"[^a-z]", "", str(c.get("gender") or "unknown").lower()) or "unknown"
            voice_name = "Piseth" if c.get("assigned_voice") == "km-KH-PisethNeural" else (
                "Sreymom" if c.get("assigned_voice") == "km-KH-SreymomNeural" else "unassigned"
            )
            arcname = f"sub_{sid:04d}_{cid_safe}_{gender_safe}_{voice_name}.mp3"
            zf.write(p, arcname=arcname)
            manifest.append(
                {
                    "subtitle_id": sid,
                    "filename": arcname,
                    "start_time": c.get("start_time"),
                    "end_time": c.get("end_time"),
                    "start_ms": c.get("start_ms"),
                    "end_ms": c.get("end_ms"),
                    "audio_duration_ms": c.get("audio_duration_ms"),
                    "character_id": c.get("character_id"),
                    "gender": c.get("gender"),
                    "voice_id": c.get("assigned_voice"),
                    "overflow_warning": c.get("overflow_warning", False),
                    "overlap_warning": c.get("overlap_warning", False),
                }
            )
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))

    return zip_path
