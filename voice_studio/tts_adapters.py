"""Strict two-voice Microsoft Edge TTS adapter for Khmer Neural voices.

ONLY two voices are permitted in StreamVault AI Voice Studio:
- km-KH-PisethNeural  (Piseth, Male)
- km-KH-SreymomNeural (Sreymom, Female)

No third voice and no silent voice fallback are allowed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import edge_tts

MALE_VOICE_ID = "km-KH-PisethNeural"
FEMALE_VOICE_ID = "km-KH-SreymomNeural"

VOICE_REGISTRY: dict[str, dict[str, str]] = {
    MALE_VOICE_ID: {
        "voice_id": MALE_VOICE_ID,
        "display_name": "Piseth",
        "gender": "male",
        "engine": "edge_tts",
        "language": "km-KH",
    },
    FEMALE_VOICE_ID: {
        "voice_id": FEMALE_VOICE_ID,
        "display_name": "Sreymom",
        "gender": "female",
        "engine": "edge_tts",
        "language": "km-KH",
    },
}

ALLOWED_VOICE_IDS: frozenset[str] = frozenset(VOICE_REGISTRY.keys())

GENDER_TO_VOICE: dict[str, str] = {
    "male": MALE_VOICE_ID,
    "female": FEMALE_VOICE_ID,
}

VOICE_ALIAS_MAP: dict[str, str] = {
    "piseth": MALE_VOICE_ID,
    "km-kh-pisethneural": MALE_VOICE_ID,
    "sreymom": FEMALE_VOICE_ID,
    "km-kh-sreymomneural": FEMALE_VOICE_ID,
}


class TTSUnavailableError(RuntimeError):
    """Raised when a requested voice is not one of the two permitted Khmer voices."""


class TTSSynthesisError(RuntimeError):
    """Raised when Edge TTS fails to synthesize valid audio for the requested voice."""


def normalize_voice_id(value: str | None) -> str | None:
    """Resolve a display name or voice ID to one of the two permitted voice IDs.

    Returns None when value is empty/None. Raises TTSUnavailableError for any
    disallowed voice name or ID.
    """
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    normalized = VOICE_ALIAS_MAP.get(raw.lower())
    if not normalized:
        raise TTSUnavailableError(
            f"Voice '{raw}' is not permitted. Only Piseth ({MALE_VOICE_ID}) "
            f"and Sreymom ({FEMALE_VOICE_ID}) are allowed."
        )
    return normalized


def default_voice_for_gender(gender: str | None) -> str | None:
    """Return the strict voice ID for male/female, or None for unknown."""
    g = (gender or "").strip().lower()
    return GENDER_TO_VOICE.get(g)


class EdgeTTSAdapter:
    """Microsoft Edge TTS adapter bound strictly to one Khmer Neural voice."""

    def __init__(self, voice_id: str, display_name: str, gender: str) -> None:
        if voice_id not in ALLOWED_VOICE_IDS:
            raise TTSUnavailableError(f"Disallowed voice ID: {voice_id}")
        self.voice_id = voice_id
        self.display_name = display_name
        self.gender = gender
        self.engine_name = "edge_tts"

    def is_available(self) -> tuple[bool, str | None]:
        return True, None

    async def synthesize(
        self,
        text: str,
        out_path: Path,
        rate: str = "+0%",
        volume: str = "+0%",
    ) -> Path:
        clean_text = (text or "").strip()
        if not clean_text:
            raise ValueError("Cannot synthesize empty subtitle text.")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            communicate = edge_tts.Communicate(
                text=clean_text,
                voice=self.voice_id,
                rate=rate,
                volume=volume,
            )
            await communicate.save(str(out_path))
        except Exception as exc:
            out_path.unlink(missing_ok=True)
            raise TTSSynthesisError(
                f"Edge TTS failed for {self.display_name} ({self.voice_id}): {exc}"
            ) from exc

        if not out_path.exists() or out_path.stat().st_size == 0:
            out_path.unlink(missing_ok=True)
            raise TTSSynthesisError(
                f"Edge TTS returned empty audio for {self.display_name} ({self.voice_id})."
            )
        return out_path


class TTSManager:
    """Registry containing strictly Piseth and Sreymom (never substitutes voices)."""

    def __init__(self) -> None:
        self.adapters: dict[str, EdgeTTSAdapter] = {
            MALE_VOICE_ID: EdgeTTSAdapter(
                voice_id=MALE_VOICE_ID,
                display_name="Piseth",
                gender="male",
            ),
            FEMALE_VOICE_ID: EdgeTTSAdapter(
                voice_id=FEMALE_VOICE_ID,
                display_name="Sreymom",
                gender="female",
            ),
        }

    def list_voices(self) -> list[dict[str, Any]]:
        return [
            {
                "voice_id": adapter.voice_id,
                "display_name": adapter.display_name,
                "gender": adapter.gender,
                "engine": adapter.engine_name,
                "language": "km-KH",
                "available": True,
                "unavailable_reason": None,
            }
            for adapter in self.adapters.values()
        ]

    def get_adapter(self, voice_id: str) -> EdgeTTSAdapter:
        canonical = normalize_voice_id(voice_id)
        if not canonical or canonical not in self.adapters:
            raise TTSUnavailableError(
                f"Voice '{voice_id}' is not allowed. Only {MALE_VOICE_ID} and {FEMALE_VOICE_ID} exist."
            )
        return self.adapters[canonical]


tts_manager = TTSManager()
