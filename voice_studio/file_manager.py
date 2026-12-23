"""Safe temporary file & session storage manager for ephemeral environments (Render)."""

from __future__ import annotations

import re
import shutil
import tempfile
import time
from pathlib import Path

VOICE_TMP_ROOT = Path(tempfile.gettempdir()) / "streamvault_voice_studio"
VOICE_TMP_ROOT.mkdir(parents=True, exist_ok=True)

SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")
SAFE_FILENAME_RE = re.compile(r"[^a-zA-Z0-9._-]+")

ALLOWED_SRT_EXTS = {".srt", ".txt"}
MAX_SRT_BYTES = 5 * 1024 * 1024  # 5 MB
DEFAULT_TTL_SECONDS = 2 * 60 * 60  # 2 hours


class FileValidationError(ValueError):
    """Raised when a session ID, filename, file type, or size check fails."""


def validate_session_id(session_id: str) -> str:
    cleaned = (session_id or "").strip()
    if not SESSION_ID_RE.match(cleaned):
        raise FileValidationError(
            "Invalid session_id. Must be 4-64 alphanumeric characters, '-' or '_'."
        )
    return cleaned


def sanitize_filename(name: str, default: str = "file") -> str:
    base = Path(name or default).name
    cleaned = SAFE_FILENAME_RE.sub("_", base).strip("._-")
    if not cleaned:
        cleaned = default
    return cleaned[:100]


def safe_child_path(base_dir: Path, *parts: str) -> Path:
    """Resolve child path inside base_dir, raising FileValidationError on traversal."""
    root = base_dir.resolve()
    candidate = root.joinpath(*parts).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise FileValidationError("Path traversal attempt rejected.") from exc
    return candidate


def get_session_dir(session_id: str) -> Path:
    sid = validate_session_id(session_id)
    sess_dir = safe_child_path(VOICE_TMP_ROOT, sid)
    sess_dir.mkdir(parents=True, exist_ok=True)
    # Touch directory mtime to track activity for TTL cleanup
    try:
        sess_dir.touch(exist_ok=True)
    except OSError:
        pass
    return sess_dir


def validate_srt_upload(filename: str | None, raw_bytes: bytes) -> str:
    """Validate uploaded SRT file type, size, and UTF-8 decoding."""
    ext = Path(filename or "subtitles.srt").suffix.lower()
    if ext not in ALLOWED_SRT_EXTS:
        raise FileValidationError(
            f"Unsupported subtitle file type '{ext}'. Allowed: .srt, .txt."
        )
    if len(raw_bytes) == 0:
        raise FileValidationError("Uploaded SRT file is empty.")
    if len(raw_bytes) > MAX_SRT_BYTES:
        raise FileValidationError("SRT file exceeds the 5 MB upload limit.")

    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FileValidationError(
            "SRT file must be UTF-8 encoded (supports Khmer, Chinese, and English)."
        ) from exc

    if not text.strip():
        raise FileValidationError("Uploaded SRT file contains no text.")
    return text


def cleanup_expired_files(ttl_seconds: int = DEFAULT_TTL_SECONDS) -> list[str]:
    """Delete session directories and loose preview files older than ttl_seconds."""
    now = time.time()
    removed: list[str] = []
    if not VOICE_TMP_ROOT.exists():
        return removed

    for entry in VOICE_TMP_ROOT.iterdir():
        try:
            age = now - entry.stat().st_mtime
            if age <= ttl_seconds:
                continue
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
            removed.append(entry.name)
        except OSError:
            continue
    return removed


def delete_session_files(session_id: str) -> None:
    sid = validate_session_id(session_id)
    sess_dir = safe_child_path(VOICE_TMP_ROOT, sid)
    if sess_dir.exists():
        shutil.rmtree(sess_dir, ignore_errors=True)
