"""Audio generation, duration measurement, timeline mixing, and export utilities."""

from __future__ import annotations

import asyncio
import json
import subprocess
import zipfile
from pathlib import Path
from typing import Any

from .tts_adapters import tts_manager


def get_audio_duration_ms(file_path: Path) -> int:
    """Return duration in milliseconds using ffprobe."""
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
        )
        data = json.loads(out.decode("utf-8"))
        dur_sec = float(data["format"]["duration"])
        return int(round(dur_sec * 1000))
    except Exception:
        return 0


def split_long_text(text: str, max_chars: int = 300) -> list[str]:
    """Safely split long dialogue into smaller chunks without cutting words."""
    clean = (text or "").strip()
    if len(clean) <= max_chars:
        return [clean] if clean else []

    chunks: list[str] = []
    current = ""
    for part in clean.replace("។", "។\n").replace(".", ".\n").split("\n"):
        part = part.strip()
        if not part:
            continue
        if len(current) + len(part) + 1 <= max_chars:
            current = f"{current} {part}".strip()
        else:
            if current:
                chunks.append(current)
            current = part
    if current:
        chunks.append(current)
    return chunks or [clean]


async def generate_clip(
    text: str,
    voice_id: str,
    out_mp3: Path,
    rate: str = "+0%",
    volume: str = "+0%",
) -> int:
    """Generate a single subtitle audio clip and return its duration in ms."""
    adapter = tts_manager.get_adapter(voice_id)
    parts = split_long_text(text)
    if len(parts) <= 1:
        await adapter.synthesize(text, out_mp3, rate=rate, volume=volume)
        return await asyncio.to_thread(get_audio_duration_ms, out_mp3)

    # Synthesize chunks and concatenate via ffmpeg
    part_files: list[Path] = []
    for idx, part in enumerate(parts):
        pf = out_mp3.with_name(f"{out_mp3.stem}_p{idx}.mp3")
        await adapter.synthesize(part, pf, rate=rate, volume=volume)
        part_files.append(pf)

    list_file = out_mp3.with_name(f"{out_mp3.stem}_list.txt")
    list_file.write_text(
        "\n".join(f"file '{p.as_posix()}'" for p in part_files),
        encoding="utf-8",
    )
    try:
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
                "-c:a",
                "libmp3lame",
                "-q:a",
                "2",
                str(out_mp3),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    finally:
        list_file.unlink(missing_ok=True)
        for pf in part_files:
            pf.unlink(missing_ok=True)

    return await asyncio.to_thread(get_audio_duration_ms, out_mp3)


def mix_timeline_audio_sync(
    clips: list[dict[str, Any]],
    out_path: Path,
    output_format: str = "mp3",
) -> Path:
    """Mix clips onto a synchronized timeline preserving original SRT start_ms."""
    valid_clips = [c for c in clips if c.get("path") and Path(c["path"]).exists()]
    if not valid_clips:
        raise ValueError("No generated audio clips available to mix.")

    # Calculate total timeline duration
    max_end_ms = max(
        int(c.get("start_ms", 0)) + max(int(c.get("audio_duration_ms", 0)), 500)
        for c in valid_clips
    )
    total_sec = max(1.0, (max_end_ms + 500) / 1000.0)

    cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={total_sec:.3f}"]
    filter_parts: list[str] = []
    mix_inputs = ["[0:a]"]

    for idx, clip in enumerate(valid_clips, start=1):
        cmd.extend(["-i", str(clip["path"])])
        delay_ms = max(0, int(clip.get("start_ms", 0)))
        filter_parts.append(
            f"[{idx}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
            f"adelay={delay_ms}|{delay_ms}[a{idx}]"
        )
        mix_inputs.append(f"[a{idx}]")

    filter_complex = ";".join(filter_parts) + f";{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:normalize=0[out]"
    cmd.extend(["-filter_complex", filter_complex, "-map", "[out]"])

    if output_format == "wav":
        cmd.extend(["-c:a", "pcm_s16le", str(out_path)])
    else:
        cmd.extend(["-c:a", "libmp3lame", "-q:a", "2", str(out_path)])

    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out_path


def package_individual_clips_zip(clips: list[dict[str, Any]], zip_path: Path) -> Path:
    """Package individual subtitle audio clips into a ZIP archive."""
    valid_clips = [c for c in clips if c.get("path") and Path(c["path"]).exists()]
    if not valid_clips:
        raise ValueError("No generated audio clips available to package.")

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for c in valid_clips:
            p = Path(c["path"])
            arcname = f"sub_{int(c['id']):04d}_{c.get('character_id', 'UNK')}_{c.get('gender', 'unknown')}.mp3"
            zf.write(p, arcname=arcname)
    return zip_path
