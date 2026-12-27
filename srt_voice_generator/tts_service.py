"""Edge TTS synthesis service strictly using km-KH-PisethNeural and km-KH-SreymomNeural."""

from __future__ import annotations

from pathlib import Path
import edge_tts

MALE_VOICE = "km-KH-PisethNeural"
FEMALE_VOICE = "km-KH-SreymomNeural"
ALLOWED_VOICES = {MALE_VOICE, FEMALE_VOICE}


async def synthesize_subtitle_mp3(text: str, voice: str, output_path: Path) -> Path:
    """Synthesize natural continuous speech for a subtitle into an MP3 file."""
    if voice not in ALLOWED_VOICES:
        raise ValueError(f"Unsupported voice '{voice}'. Only {MALE_VOICE} and {FEMALE_VOICE} are allowed.")

    clean_text = " ".join(text.strip().splitlines()).strip()
    if not clean_text:
        raise ValueError("Subtitle text cannot be empty.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    communicate = edge_tts.Communicate(text=clean_text, voice=voice)
    await communicate.save(str(output_path))

    if not output_path.exists() or output_path.stat().st_size == 0:
        raise RuntimeError(f"Edge TTS produced empty audio for voice {voice}.")

    return output_path
