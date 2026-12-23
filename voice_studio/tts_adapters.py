"""Modular TTS Engine Adapters: KH001 (adapter interface) & Microsoft Edge TTS (Khmer)."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import edge_tts


class TTSUnavailableError(RuntimeError):
    """Raised when a requested TTS engine or voice is not available."""


class BaseTTSAdapter(ABC):
    voice_id: str
    display_name: str
    gender: str
    engine_name: str

    @abstractmethod
    def is_available(self) -> tuple[bool, str | None]:
        ...

    @abstractmethod
    async def synthesize(
        self,
        text: str,
        out_path: Path,
        rate: str = "+0%",
        volume: str = "+0%",
    ) -> Path:
        ...


class KH001Adapter(BaseTTSAdapter):
    """Clean adapter interface for the local KH001 CPU ULTRA LITE V2 engine."""

    voice_id = "kh001_ultra_lite_v2"
    display_name = "KH001 CPU ULTRA LITE V2 (Male)"
    gender = "male"
    engine_name = "kh001"

    def __init__(self) -> None:
        # Optional future hook: set KH001_ENGINE_URL or KH001_MODEL_PATH when connected
        self.engine_url = os.environ.get("KH001_ENGINE_URL", "").strip()

    def is_available(self) -> tuple[bool, str | None]:
        if not self.engine_url:
            return (
                False,
                "KH001 CPU ULTRA LITE V2 is a local engine and is not connected on this server. "
                "Please select km-KH-PisethNeural or connect KH001_ENGINE_URL.",
            )
        return True, None

    async def synthesize(
        self,
        text: str,
        out_path: Path,
        rate: str = "+0%",
        volume: str = "+0%",
    ) -> Path:
        avail, reason = self.is_available()
        if not avail:
            raise TTSUnavailableError(reason or "KH001 engine unavailable.")
        raise TTSUnavailableError("KH001 remote adapter hook not yet implemented.")


class EdgeTTSAdapter(BaseTTSAdapter):
    """Microsoft Edge TTS adapter for Khmer Neural voices."""

    def __init__(self, voice_id: str, display_name: str, gender: str) -> None:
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
            raise ValueError("Cannot synthesize empty text.")
        communicate = edge_tts.Communicate(
            text=clean_text,
            voice=self.voice_id,
            rate=rate,
            volume=volume,
        )
        await communicate.save(str(out_path))
        if not out_path.exists() or out_path.stat().st_size == 0:
            raise RuntimeError(f"Edge TTS failed to generate audio for voice {self.voice_id}.")
        return out_path


class TTSManager:
    """Registry of independent TTS voice adapters (never silently substitutes voices)."""

    def __init__(self) -> None:
        self.adapters: dict[str, BaseTTSAdapter] = {
            "kh001_ultra_lite_v2": KH001Adapter(),
            "km-KH-PisethNeural": EdgeTTSAdapter(
                voice_id="km-KH-PisethNeural",
                display_name="Piseth Neural (Male)",
                gender="male",
            ),
            "km-KH-SreymomNeural": EdgeTTSAdapter(
                voice_id="km-KH-SreymomNeural",
                display_name="Sreymom Neural (Female)",
                gender="female",
            ),
        }

    def list_voices(self) -> list[dict[str, Any]]:
        items = []
        for vid, adapter in self.adapters.items():
            avail, reason = adapter.is_available()
            items.append(
                {
                    "voice_id": vid,
                    "display_name": adapter.display_name,
                    "gender": adapter.gender,
                    "engine": adapter.engine_name,
                    "available": avail,
                    "unavailable_reason": reason,
                }
            )
        return items

    def get_adapter(self, voice_id: str) -> BaseTTSAdapter:
        adapter = self.adapters.get(voice_id)
        if not adapter:
            raise TTSUnavailableError(f"Unknown voice profile: {voice_id}")
        avail, reason = adapter.is_available()
        if not avail:
            raise TTSUnavailableError(reason or f"Voice {voice_id} is unavailable.")
        return adapter


tts_manager = TTSManager()
