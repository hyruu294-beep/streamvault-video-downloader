"""Automatic speaker & gender voice assignment for SRT subtitles.

Strictly uses only:
- Male:   km-KH-PisethNeural
- Female: km-KH-SreymomNeural

No Gemini API, no Google API, no API keys.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MALE_VOICE = "km-KH-PisethNeural"
FEMALE_VOICE = "km-KH-SreymomNeural"

# Patterns like "SpeakerName: dialogue" or "[Male] dialogue" or "(Female) dialogue"
BRACKET_GENDER_RE = re.compile(r"^\s*[\[\(]\s*([^\]\)]+?)\s*[\]\)]\s*[:\-]?\s*(.+)$")
COLON_SPEAKER_RE = re.compile(r"^\s*([^\s:：][^:：]{0,30})\s*[:：]\s*(.+)$")

MALE_KEYWORDS = {
    "male", "man", "boy", "father", "dad", "brother", "uncle", "grandfather",
    "husband", "king", "prince", "mr", "mr.", "sir", "piseth", "narrator",
    "បុរស", "ប្រុស", "លោក", "ពូ", "តា", "បងប្រុស", "ឪពុក", "ពិសិដ្ឋ",
    "男", "先生", "父亲", "爸爸", "哥哥", "弟弟", "爷爷", "叔叔",
}

FEMALE_KEYWORDS = {
    "female", "woman", "girl", "mother", "mom", "sister", "aunt", "grandmother",
    "wife", "queen", "princess", "mrs", "mrs.", "ms", "ms.", "miss", "madam",
    "sreymom", "ស្រី", "ស្ត្រី", "នារី", "អ្នកស្រី", "កញ្ញា", "មីង", "យាយ", "ម្តាយ", "ស្រីមុំ",
    "女", "女士", "小姐", "母亲", "妈妈", "姐姐", "妹妹", "奶奶", "阿姨",
}


@dataclass
class AssignmentResult:
    speaker: str
    voice: str
    gender: str  # "male" or "female"
    clean_text: str


def _infer_gender_from_label(label: str) -> str | None:
    low = label.strip().lower()
    if low in MALE_KEYWORDS:
        return "male"
    if low in FEMALE_KEYWORDS:
        return "female"
    tokens = re.split(r"[\s_\-]+", low)
    for tok in tokens:
        if tok in MALE_KEYWORDS:
            return "male"
        if tok in FEMALE_KEYWORDS:
            return "female"
    return None


def assign_voices(
    subtitles: list[dict],
    default_voice: str = MALE_VOICE,
    speaker_overrides: dict[str, str] | None = None,
) -> tuple[list[dict], dict[str, str]]:
    """Assign male/female voices to parsed subtitles while keeping recurring characters consistent.

    Returns (updated_subtitles, speaker_map).
    """
    if default_voice not in (MALE_VOICE, FEMALE_VOICE):
        default_voice = MALE_VOICE

    speaker_map: dict[str, str] = {}
    if speaker_overrides:
        for k, v in speaker_overrides.items():
            if v in (MALE_VOICE, FEMALE_VOICE):
                speaker_map[k.strip()] = v

    updated: list[dict] = []
    for sub in subtitles:
        text = str(sub.get("text", "")).strip()
        speaker = ""
        clean_text = text

        # 1. Check bracketed speaker/gender tag: [Male] Hello or (Sreymom) Hello
        b_match = BRACKET_GENDER_RE.match(text)
        if b_match:
            speaker = b_match.group(1).strip()
            clean_text = b_match.group(2).strip()
        else:
            # 2. Check colon speaker prefix: "Piseth: Hello"
            c_match = COLON_SPEAKER_RE.match(text)
            if c_match:
                candidate = c_match.group(1).strip()
                # Avoid false positives on URLs or timestamps
                if not candidate.lower().startswith(("http", "https")) and not candidate.isdigit():
                    speaker = candidate
                    clean_text = c_match.group(2).strip()

        # Determine voice
        voice = sub.get("voice")
        if voice not in (MALE_VOICE, FEMALE_VOICE):
            if speaker:
                if speaker in speaker_map:
                    voice = speaker_map[speaker]
                else:
                    inferred = _infer_gender_from_label(speaker)
                    if inferred == "female":
                        voice = FEMALE_VOICE
                    elif inferred == "male":
                        voice = MALE_VOICE
                    else:
                        voice = default_voice
                    speaker_map[speaker] = voice
            else:
                voice = default_voice

        gender = "female" if voice == FEMALE_VOICE else "male"
        updated.append(
            {
                **sub,
                "speaker": speaker,
                "voice": voice,
                "gender": gender,
                # Keep original text in table so user doesn't lose anything, or clean_text if desired
                "text": text,
                "spoken_text": clean_text or text,
            }
        )

    return updated, speaker_map
