"""Character Memory & Speaker Matching system."""

from __future__ import annotations

from typing import Any


DEFAULT_VOICES = {
    "male": "kh001_ultra_lite_v2",
    "female": "km-KH-SreymomNeural",
    "unknown": "km-KH-SreymomNeural",
    "male_fallback": "km-KH-PisethNeural",
}


class CharacterMemory:
    """Maintains persistent character IDs (CHAR_001, CHAR_002, ...) and consistent voices."""

    def __init__(self) -> None:
        self.characters: dict[str, dict[str, Any]] = {}

    def load_characters(self, chars: list[dict[str, Any]], default_male_voice: str = "kh001_ultra_lite_v2") -> None:
        for c in chars:
            cid = c.get("character_id") or self._next_id()
            gender = (c.get("gender") or "unknown").lower()
            if gender not in ("male", "female", "unknown"):
                gender = "unknown"
            voice = c.get("assigned_voice") or (
                default_male_voice if gender == "male" else DEFAULT_VOICES["female"]
            )
            self.characters[cid] = {
                "character_id": cid,
                "gender": gender,
                "description": c.get("description") or "",
                "assigned_voice": voice,
                "confidence": (c.get("confidence") or "medium").lower(),
            }

    def _next_id(self) -> str:
        idx = 1
        while f"CHAR_{idx:03d}" in self.characters:
            idx += 1
        return f"CHAR_{idx:03d}"

    def ensure_character(self, cid: str, gender: str = "unknown", default_male_voice: str = "kh001_ultra_lite_v2") -> dict[str, Any]:
        if cid in self.characters:
            return self.characters[cid]
        g = gender.lower() if gender.lower() in ("male", "female", "unknown") else "unknown"
        voice = default_male_voice if g == "male" else DEFAULT_VOICES["female"]
        self.characters[cid] = {
            "character_id": cid,
            "gender": g,
            "description": "Manually or automatically added speaker",
            "assigned_voice": voice,
            "confidence": "unknown",
        }
        return self.characters[cid]

    def update_character(self, cid: str, gender: str | None = None, assigned_voice: str | None = None, description: str | None = None) -> dict[str, Any]:
        char = self.ensure_character(cid)
        if gender and gender.lower() in ("male", "female", "unknown"):
            char["gender"] = gender.lower()
        if assigned_voice:
            char["assigned_voice"] = assigned_voice
        if description is not None:
            char["description"] = description
        return char

    def merge_characters(self, source_id: str, target_id: str, subtitles: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if source_id == target_id or target_id not in self.characters:
            return subtitles
        target = self.characters[target_id]
        for sub in subtitles:
            if sub.get("character_id") == source_id:
                sub["character_id"] = target_id
                sub["gender"] = target["gender"]
                sub["assigned_voice"] = target["assigned_voice"]
        self.characters.pop(source_id, None)
        return subtitles

    def split_character(self, subtitle_ids: list[int], new_gender: str, subtitles: list[dict[str, Any]], default_male_voice: str = "kh001_ultra_lite_v2") -> tuple[str, list[dict[str, Any]]]:
        new_id = self._next_id()
        char = self.ensure_character(new_id, gender=new_gender, default_male_voice=default_male_voice)
        id_set = set(subtitle_ids)
        for sub in subtitles:
            if sub.get("id") in id_set:
                sub["character_id"] = new_id
                sub["gender"] = char["gender"]
                sub["assigned_voice"] = char["assigned_voice"]
        return new_id, subtitles

    def apply_to_subtitles(self, subtitles: list[dict[str, Any]], default_male_voice: str = "kh001_ultra_lite_v2") -> list[dict[str, Any]]:
        for sub in subtitles:
            cid = sub.get("character_id") or "UNKNOWN"
            if cid == "UNKNOWN":
                sub["gender"] = sub.get("gender") or "unknown"
                sub["assigned_voice"] = sub.get("assigned_voice") or DEFAULT_VOICES["unknown"]
                continue
            char = self.ensure_character(cid, gender=sub.get("gender") or "unknown", default_male_voice=default_male_voice)
            sub["gender"] = char["gender"]
            sub["assigned_voice"] = char["assigned_voice"]
        return subtitles
