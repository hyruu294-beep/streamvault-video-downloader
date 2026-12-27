"""FFmpeg-based audio merging, silence insertion, MP3 export, and ZIP export."""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path


async def get_audio_duration_ms(audio_path: Path) -> int:
    """Return audio duration in milliseconds using ffprobe."""
    proc = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        str(audio_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, _ = await proc.communicate()
    if proc.returncode != 0:
        return 0
    try:
        data = json.loads(stdout.decode("utf-8"))
        dur_sec = float(data["format"]["duration"])
        return max(0, int(round(dur_sec * 1000)))
    except Exception:
        return 0


async def _generate_silence_mp3(duration_ms: int, output_path: Path) -> None:
    """Generate a silent MP3 segment of exact duration_ms."""
    dur_sec = max(0.01, duration_ms / 1000.0)
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-y",
        "-f", "lavfi",
        "-i", "anullsrc=r=24000:cl=mono",
        "-t", f"{dur_sec:.3f}",
        "-c:a", "libmp3lame",
        "-b:a", "128k",
        str(output_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg silence generation failed: {stderr.decode('utf-8', errors='ignore')}")


async def combine_subtitles_to_mp3(
    items: list[dict],
    work_dir: Path,
    output_mp3: Path,
) -> Path:
    """Combine generated subtitle MP3s in order, respecting timestamps and avoiding overlap.

    If a subtitle's speech is longer than its original duration, the next subtitle's
    start is pushed forward so no words are cut off and no audio overlaps.
    """
    valid_items = [it for it in items if it.get("audio_path") and Path(it["audio_path"]).exists()]
    if not valid_items:
        raise ValueError("No generated subtitle audio files available to combine.")

    concat_list_path = work_dir / "concat_list.txt"
    silence_dir = work_dir / "silence_segments"
    silence_dir.mkdir(parents=True, exist_ok=True)

    lines: list[str] = []
    current_ms = 0

    for idx, item in enumerate(valid_items):
        audio_path = Path(item["audio_path"])
        target_start_ms = int(item.get("start_ms", 0))

        # Insert silence if target_start_ms is ahead of current_ms
        if target_start_ms > current_ms:
            gap_ms = target_start_ms - current_ms
            if gap_ms >= 20:
                sil_path = silence_dir / f"sil_{idx:04d}.mp3"
                await _generate_silence_mp3(gap_ms, sil_path)
                lines.append(f"file '{sil_path.resolve()}'")
            current_ms = target_start_ms

        lines.append(f"file '{audio_path.resolve()}'")
        dur_ms = await get_audio_duration_ms(audio_path)
        current_ms += dur_ms

    concat_list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-y",
        "-f", "concat",
        "-safe", "0",
        "-i", str(concat_list_path),
        "-c:a", "libmp3lame",
        "-b:a", "192k",
        "-ar", "24000",
        "-ac", "1",
        str(output_mp3),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    if proc.returncode != 0 or not output_mp3.exists():
        raise RuntimeError(f"FFmpeg combine failed: {stderr.decode('utf-8', errors='ignore')}")

    return output_mp3


def create_zip_archive(items: list[dict], zip_path: Path) -> Path:
    """Package all generated individual MP3 files into a ZIP archive."""
    valid_items = [it for it in items if it.get("audio_path") and Path(it["audio_path"]).exists()]
    if not valid_items:
        raise ValueError("No generated MP3 files to zip.")

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for i, item in enumerate(valid_items, start=1):
            src = Path(item["audio_path"])
            voice_tag = "Piseth_Male" if item.get("voice") == "km-KH-PisethNeural" else "Sreymom_Female"
            arcname = f"{i:04d}_{voice_tag}.mp3"
            zf.write(src, arcname=arcname)

    return zip_path
