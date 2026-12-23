"""Manual Gemini Analysis prompt generator (no API key or server-side AI requests)."""

from __future__ import annotations

from typing import Any

from .srt_parser import format_srt_for_gemini


SCHEMA_EXAMPLE = """{
  "characters": [
    {
      "character_id": "CHAR_001",
      "character_name": "Main Male Character",
      "gender": "male",
      "description": "Young man wearing a black jacket",
      "voice": "Piseth",
      "confidence": 0.95
    },
    {
      "character_id": "CHAR_002",
      "character_name": "Main Female Character",
      "gender": "female",
      "description": "Young woman with long hair",
      "voice": "Sreymom",
      "confidence": 0.92
    }
  ],
  "subtitle_assignments": [
    {
      "subtitle_id": 1,
      "character_id": "CHAR_001",
      "text": "Example dialogue",
      "confidence": 0.96
    },
    {
      "subtitle_id": 2,
      "character_id": "CHAR_002",
      "text": "Example dialogue",
      "confidence": 0.94
    }
  ]
}"""


def build_gemini_analysis_prompt(subtitles: list[dict[str, Any]] | None = None, include_srt: bool = False) -> str:
    """Generate the complete prompt for the user to paste manually into gemini.google.com."""
    prompt = f"""You are an expert film dialogue and character speaker analyst.
I have uploaded a video and provided its SRT subtitle lines below.

TASK:
Analyze the uploaded video together with the SRT subtitles, identify every distinct speaking character, and map each subtitle line to the exact character who speaks it.

STRICT RULES:
1. Analyze the uploaded video carefully (visual appearance, lip movement, body language, camera cuts, off-screen speech, and voice continuity).
2. Identify every distinct speaking character and assign a stable, consistent ID: CHAR_001, CHAR_002, CHAR_003, etc.
3. Identify whether each character is "male", "female", or "unknown".
4. Distinguish different characters even when they have the same gender (do NOT merge two different men into one character or two different women into one character).
5. Analyze dialogue context and scene continuity across turns (do NOT blindly assume the person shown on screen is always the one speaking).
6. Match every SRT subtitle line to the correct character_id using its exact subtitle_id.
7. Keep character IDs consistent throughout the entire video.
8. Only assign TWO permitted Khmer TTS voice names:
   - Male character -> "Piseth"
   - Female character -> "Sreymom"
   - Unknown character -> "" (leave voice empty)
   NEVER invent or output any other voice name.
9. Avoid assigning every uncertain line to the same character.
10. Use "UNKNOWN" as character_id when the speaker cannot be determined reliably.
11. Include numeric confidence scores between 0.0 and 1.0 for every character and every subtitle assignment.
12. NEVER invent, translate, paraphrase, or remove dialogue.
13. Preserve exact original subtitle_id values and original timestamps.
14. Return VALID JSON ONLY — no markdown explanation, no commentary before or after the JSON.

REQUIRED JSON STRUCTURE (example schema — replace with real analysis of the uploaded video and SRT):
{SCHEMA_EXAMPLE}"""

    if include_srt and subtitles:
        srt_block = format_srt_for_gemini(subtitles)
        prompt += f"\n\nSRT SUBTITLES TO ANALYZE:\n{srt_block}"

    return prompt
