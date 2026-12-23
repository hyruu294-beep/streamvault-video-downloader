"""Google Gemini Video & Character Analysis integration using Files API."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types


def _get_client() -> genai.Client:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not configured on the server. "
            "Please add GEMINI_API_KEY in your Render environment variables."
        )
    return genai.Client(api_key=api_key)


def analyze_video_and_match_srt_sync(
    video_path: Path,
    subtitles: list[dict[str, Any]],
) -> dict[str, Any]:
    """Upload video to Gemini Files API, analyze characters, and match SRT lines."""
    client = _get_client()

    uploaded = client.files.upload(file=str(video_path))
    try:
        # Poll until Gemini finishes processing the video
        max_wait = 180
        waited = 0
        while getattr(uploaded.state, "name", str(uploaded.state)) == "PROCESSING":
            if waited >= max_wait:
                raise TimeoutError("Gemini video processing timed out.")
            time.sleep(3)
            waited += 3
            uploaded = client.files.get(name=uploaded.name)

        state_name = getattr(uploaded.state, "name", str(uploaded.state))
        if state_name == "FAILED":
            raise RuntimeError("Gemini failed to process the uploaded video.")

        srt_summary = [
            {
                "id": s["id"],
                "start_time": s["start_time"],
                "end_time": s["end_time"],
                "text": s["original_text"],
            }
            for s in subtitles
        ]

        prompt = (
            "You are an expert video character & dialogue analyst.\n"
            "Analyze the attached video and the provided SRT subtitle list.\n\n"
            "RULES:\n"
            "1. Identify recurring characters with persistent IDs: CHAR_001, CHAR_002, CHAR_003, etc.\n"
            "2. Determine gender presentation (male, female, or unknown) using visual appearance and contextual evidence—NEVER solely from voice pitch.\n"
            "3. Do NOT assume the person visible on screen is always the speaker; account for off-screen dialogue.\n"
            "4. If you cannot confidently identify a speaker for a subtitle, set character_id to 'UNKNOWN' and confidence to 'unknown' or 'low'.\n"
            "5. Match EVERY subtitle ID in the list to a character_id and confidence ('high', 'medium', 'low', 'unknown').\n\n"
            "Return ONLY valid JSON with this exact structure:\n"
            "{\n"
            '  "characters": [\n'
            '    {"character_id": "CHAR_001", "gender": "male", "description": "Short visual description", "confidence": "high"}\n'
            "  ],\n"
            '  "matches": [\n'
            '    {"id": 1, "character_id": "CHAR_001", "gender": "male", "confidence": "high"}\n'
            "  ]\n"
            "}\n\n"
            f"SRT SUBTITLES:\n{json.dumps(srt_summary, ensure_ascii=False)}"
        )

        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=[uploaded, prompt],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.2,
            ),
        )

        raw_text = (response.text or "").strip()
        # Strip markdown fences if present
        raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.DOTALL)
        data = json.loads(raw_text)
        return {
            "characters": data.get("characters", []),
            "matches": data.get("matches", []),
        }
    finally:
        try:
            client.files.delete(name=uploaded.name)
        except Exception:
            pass
