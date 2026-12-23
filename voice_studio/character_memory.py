"""Character Memory & Consistent Two-Voice Assignment System.

Guarantees:
- Each character keeps a stable ID and the exact same voice across all subtitles.
- Only Piseth (km-KH-PisethNeural) and Sreymom (km-KH-SreymomNeural) are allowed.
- UNKNOWN speakers are never guessed automatically.
"""

from __future__ import annotations

from typing import Any

from .tts_adapters import (
    FEMALE_VOICE_ID,
    MALE_VOICE_ID,
    default_voice_for_gender,
    normalize_voice_id,
)


def _voice_label(voice_id: str | None) -> str | None:
    if voice_id == MALE_VOICE_ID:
        return "Piseth"
    if voice_id == FEMALE_VOICE_ID:
        return "Sreymom"
    return None


class CharacterMemory:
    """Maintains persistent character profiles and consistent voice mapping per project."""

    def __init__(self) -> None:
        self.characters: dict[str, dict[str, Any]] = {}

    def reset(self) -> None:
        self.characters.clear()

    def _next_id(self) -> str:
        idx = 1
        while f"CHAR_{idx:03d}" in self.characters:
            idx += 1
        return f"CHAR_{idx:03d}"

    def load_characters(self, chars: list[dict[str, Any]]) -> None:
        self.characters.clear()
        for c in chars:
            cid = str(c.get("character_id") or "").strip() or self._next_id()
            if cid.upper() == "UNKNOWN":
                continue
            gender = str(c.get("gender") or "unknown").strip().lower()
            if gender not in ("male", "female", "unknown"):
                gender = "unknown"

            raw_voice = c.get("assigned_voice") or c.get("voice")
            assigned_voice = normalize_voice_id(raw_voice) if raw_voice else default_voice_for_gender(gender)

            self.characters[cid] = {
                "character_id": cid,
                "character_name": str(c.get("character_name") or cid).strip() or cid,
                "gender": gender,
                "description": str(c.get("description") or "").strip(),
                "assigned_voice": assigned_voice,
                "voice_label": _voice_label(assigned_voice),
                "confidence": c.get("confidence"),
                "subtitle_count": 0,
            }

    def ensure_character(
        self,
        cid: str,
        gender: str = "unknown",
        character_name: str | None = None,
        assigned_voice: str | None = None,
        description: str = "",
    ) -> dict[str, Any]:
        clean_id = (cid or "").strip()
        if not clean_id or clean_id.upper() == "UNKNOWN":
            raise ValueError("Cannot create a persistent profile for UNKNOWN.")
        if clean_id in self.characters:
            return self.characters[clean_id]

        g = (gender or "unknown").strip().lower()
        if g not in ("male", "female", "unknown"):
            g = "unknown"

        voice = normalize_voice_id(assigned_voice) if assigned_voice else default_voice_for_gender(g)
        self.characters[clean_id] = {
            "character_id": clean_id,
            "character_name": (character_name or clean_id).strip() or clean_id,
            "gender": g,
            "description": description.strip(),
            "assigned_voice": voice,
            "voice_label": _voice_label(voice),
            "confidence": None,
            "subtitle_count": 0,
        }
        return self.characters[clean_id]

    def update_character(
        self,
        cid: str,
        character_name: str | None = None,
        gender: str | None = None,
        assigned_voice: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        clean_id = (cid or "").strip()
        if clean_id.upper() == "UNKNOWN":
            raise ValueError("UNKNOWN cannot be edited directly. Assign subtitles to a character ID instead.")
        char = self.ensure_character(clean_id)

        if character_name is not None and character_name.strip():
            char["character_name"] = character_name.strip()[:120]

        prev_gender = char["gender"]
        if gender is not None:
            g = gender.strip().lower()
            if g not in ("male", "female", "unknown"):
                raise ValueError(f"Invalid gender '{gender}'. Must be male, female, or unknown.")
            char["gender"] = g

        if assigned_voice is not None:
            if str(assigned_voice).strip() == "":
                char["assigned_voice"] = None
            else:
                # Strictly validates only Piseth / Sreymom
                char["assigned_voice"] = normalize_voice_id(assigned_voice)
        elif gender is not None and char["gender"] != prev_gender:
            # Automatically align voice when gender changes explicitly without custom voice override
            char["assigned_voice"] = default_voice_for_gender(char["gender"])

        char["voice_label"] = _voice_label(char["assigned_voice"])

        if description is not None:
            char["description"] = description.strip()[:500]
        return char

    def merge_characters(
        self,
        source_id: str,
        target_id: str,
        subtitles: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        src = (source_id or "").strip()
        dst = (target_id or "").strip()
        if src == dst:
            raise ValueError("Source and target character IDs must be different.")
        if dst not in self.characters:
            raise KeyError(f"Target character '{dst}' does not exist.")
        if src not in self.characters and src != "UNKNOWN":
            raise KeyError(f"Source character '{src}' does not exist.")

        target = self.characters[dst]
        for sub in subtitles:
            if sub.get("character_id") == src:
                sub["character_id"] = dst
                sub["character_name"] = target["character_name"]
                sub["gender"] = target["gender"]
                sub["assigned_voice"] = target["assigned_voice"]
        if src != "UNKNOWN":
            self.characters.pop(src, None)
        self.recompute_counts(subtitles)
        return subtitles

    def split_character(
        self,
        subtitle_ids: list[int],
        new_gender: str,
        subtitles: list[dict[str, Any]],
        new_name: str | None = None,
        new_voice: str | None = None,
        description: str = "",
    ) -> tuple[str, list[dict[str, Any]]]:
        if not subtitle_ids:
            raise ValueError("Select at least one subtitle to split into a new character.")

        g = (new_gender or "unknown").strip().lower()
        if g not in ("male", "female", "unknown"):
            raise ValueError(f"Invalid gender '{new_gender}'. Must be male, female, or unknown.")

        new_id = self._next_id()
        voice = normalize_voice_id(new_voice) if new_voice else default_voice_for_gender(g)
        char = self.ensure_character(
            new_id,
            gender=g,
            character_name=new_name or new_id,
            assigned_voice=voice,
            description=description or "Split manually from existing character",
        )
        id_set = {int(i) for i in subtitle_ids}
        matched = 0
        for sub in subtitles:
            if int(sub.get("id", -1)) in id_set:
                sub["character_id"] = new_id
                sub["character_name"] = char["character_name"]
                sub["gender"] = char["gender"]
                sub["assigned_voice"] = char["assigned_voice"]
                matched += 1
        if matched == 0:
            self.characters.pop(new_id, None)
            raise ValueError("None of the selected subtitle IDs were found.")

        self.recompute_counts(subtitles)
        return new_id, subtitles

    def apply_to_subtitles(self, subtitles: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for sub in subtitles:
            cid = str(sub.get("character_id") or "UNKNOWN").strip() or "UNKNOWN"
            if cid.upper() == "UNKNOWN":
                sub["character_id"] = "UNKNOWN"
                sub["character_name"] = "UNKNOWN"
                # Never auto-guess gender/voice for UNKNOWN lines unless explicitly set by user
                if sub.get("gender") not in ("male", "female", "unknown"):
                    sub["gender"] = "unknown"
                if sub.get("assigned_voice"):
                    sub["assigned_voice"] = normalize_voice_id(sub["assigned_voice"])
                else:
                    sub["assigned_voice"] = None
                continue

            char = self.ensure_character(
                cid,
                gender=sub.get("gender") or "unknown",
                assigned_voice=sub.get("assigned_voice"),
            )
            sub["character_id"] = char["character_id"]
            sub["character_name"] = char["character_name"]
            sub["gender"] = char["gender"]
            sub["assigned_voice"] = char["assigned_voice"]

        self.recompute_counts(subtitles)
        return subtitles

    def recompute_counts(self, subtitles: list[dict[str, Any]]) -> None:
        counts: dict[str, int] = {}
        for sub in subtitles:
            cid = sub.get("character_id") or "UNKNOWN"
            counts[cid] = counts.get(cid, 0) + 1
        for cid, char in self.characters.items():
            char["subtitle_count"] = counts.get(cid, 0)

    def as_list(self) -> list[dict[str, Any]]:
        return list(self.characters.values())
