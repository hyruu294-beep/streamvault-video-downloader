"""Environment configuration for StreamVault Voice Bot."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class TelegramConfig:
    bot_token: str
    bot_username: str
    webhook_secret: str
    webhook_base_url: str
    allowed_user_ids: frozenset[int]
    max_srt_bytes: int = 2 * 1024 * 1024  # 2 MB

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.webhook_secret)

    @property
    def bot_url(self) -> str:
        username = self.bot_username.lstrip("@") or "StreamVaultVoiceBot"
        return f"https://t.me/{username}"

    @property
    def webhook_url(self) -> str:
        base = self.webhook_base_url.rstrip("/")
        return f"{base}/api/telegram/webhook"


def get_telegram_config() -> TelegramConfig:
    raw_allowed = os.getenv("TELEGRAM_ALLOWED_USER_IDS", "").strip()
    allowed_ids: set[int] = set()
    if raw_allowed:
        for part in raw_allowed.split(","):
            part = part.strip()
            if part.isdigit():
                allowed_ids.add(int(part))

    return TelegramConfig(
        bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        bot_username=os.getenv("TELEGRAM_BOT_USERNAME", "StreamVaultVoiceBot").strip() or "StreamVaultVoiceBot",
        webhook_secret=os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip(),
        webhook_base_url=os.getenv(
            "TELEGRAM_WEBHOOK_BASE_URL",
            "https://streamvault-video-downloader.onrender.com",
        ).strip(),
        allowed_user_ids=frozenset(allowed_ids),
    )
