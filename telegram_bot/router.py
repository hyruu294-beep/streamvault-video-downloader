"""FastAPI router for Telegram Bot webhook and status."""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request

from srt_voice_generator.tts_service import FEMALE_VOICE, MALE_VOICE

from .client import TelegramClient
from .config import get_telegram_config
from .handlers import telegram_bot_service

router = APIRouter(prefix="/api/telegram", tags=["Telegram Bot"])


@router.get("/status")
async def telegram_status() -> dict[str, Any]:
    """Return Telegram Bot configuration status without exposing secrets."""
    cfg = get_telegram_config()
    return {
        "configured": cfg.is_configured,
        "bot_name": "StreamVault Voice Bot",
        "bot_username": cfg.bot_username.lstrip("@"),
        "bot_url": cfg.bot_url,
        "voices": [
            {"id": MALE_VOICE, "label": "Piseth (Male)"},
            {"id": FEMALE_VOICE, "label": "Sreymom (Female)"},
        ],
    }


@router.post("/webhook")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict[str, bool]:
    """Secure HTTPS webhook endpoint for Telegram Bot updates."""
    cfg = get_telegram_config()
    if not cfg.is_configured:
        raise HTTPException(status_code=503, detail="Telegram bot is not configured.")

    if not x_telegram_bot_api_secret_token or not hmac.compare_digest(
        x_telegram_bot_api_secret_token, cfg.webhook_secret
    ):
        raise HTTPException(status_code=403, detail="Invalid webhook secret token.")

    try:
        update = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    client = TelegramClient(cfg.bot_token)
    await telegram_bot_service.handle_update(update, client, cfg)
    return {"ok": True}


@router.post("/setup-webhook")
async def setup_webhook(
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Manually register the Telegram webhook (requires matching secret header)."""
    cfg = get_telegram_config()
    if not cfg.is_configured:
        raise HTTPException(status_code=503, detail="Telegram bot is not configured.")

    if not x_telegram_bot_api_secret_token or not hmac.compare_digest(
        x_telegram_bot_api_secret_token, cfg.webhook_secret
    ):
        raise HTTPException(status_code=403, detail="Invalid webhook secret token.")

    client = TelegramClient(cfg.bot_token)
    result = await client.set_webhook(cfg.webhook_url, cfg.webhook_secret)
    return {"ok": True, "webhook_url": cfg.webhook_url, "telegram_result": result}
