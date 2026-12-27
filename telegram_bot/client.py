"""Async Telegram Bot API client using httpx."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx


class TelegramAPIError(RuntimeError):
    """Raised when Telegram Bot API returns an error."""


class TelegramClient:
    def __init__(self, bot_token: str, timeout: float = 30.0) -> None:
        self._token = bot_token
        self._timeout = timeout

    @property
    def _base_url(self) -> str:
        return f"https://api.telegram.org/bot{self._token}"

    async def _post(self, method: str, json_data: dict[str, Any] | None = None) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(f"{self._base_url}/{method}", json=json_data or {})
            data = resp.json()
            if not resp.is_success or not data.get("ok"):
                desc = data.get("description", f"HTTP {resp.status_code}")
                raise TelegramAPIError(f"Telegram API {method} failed: {desc}")
            return data.get("result", {})

    async def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return await self._post("sendMessage", payload)

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return await self._post("editMessageText", payload)

    async def answer_callback_query(self, callback_query_id: str, text: str = "") -> None:
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text
        await self._post("answerCallbackQuery", payload)

    async def get_file(self, file_id: str) -> dict[str, Any]:
        return await self._post("getFile", {"file_id": file_id})

    async def download_file_bytes(self, file_path: str, max_bytes: int) -> bytes:
        url = f"https://api.telegram.org/file/bot{self._token}/{file_path}"
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(url)
            if not resp.is_success:
                raise TelegramAPIError(f"Failed to download file: HTTP {resp.status_code}")
            if len(resp.content) > max_bytes:
                raise ValueError(f"File exceeds maximum allowed size ({max_bytes} bytes).")
            return resp.content

    async def send_audio(
        self,
        chat_id: int,
        audio_path: Path,
        caption: str = "",
        title: str = "StreamVault_SRT_Voice",
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=60.0) as client:
            with audio_path.open("rb") as f:
                files = {"audio": (audio_path.name, f, "audio/mpeg")}
                data = {"chat_id": str(chat_id), "title": title}
                if caption:
                    data["caption"] = caption
                resp = await client.post(f"{self._base_url}/sendAudio", data=data, files=files)
                res_json = resp.json()
                if not resp.is_success or not res_json.get("ok"):
                    desc = res_json.get("description", f"HTTP {resp.status_code}")
                    raise TelegramAPIError(f"Telegram sendAudio failed: {desc}")
                return res_json.get("result", {})

    async def set_webhook(self, url: str, secret_token: str) -> dict[str, Any]:
        return await self._post(
            "setWebhook",
            {
                "url": url,
                "secret_token": secret_token,
                "allowed_updates": ["message", "callback_query"],
            },
        )

    async def send_video(
        self,
        chat_id: int,
        video_path: Path,
        caption: str = "",
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=120.0) as client:
            with video_path.open("rb") as f:
                files = {"video": (video_path.name, f, "video/mp4")}
                data: dict[str, str] = {"chat_id": str(chat_id), "supports_streaming": "true"}
                if caption:
                    data["caption"] = caption
                resp = await client.post(f"{self._base_url}/sendVideo", data=data, files=files)
                res_json = resp.json()
                if not resp.is_success or not res_json.get("ok"):
                    desc = res_json.get("description", f"HTTP {resp.status_code}")
                    raise TelegramAPIError(f"Telegram sendVideo failed: {desc}")
                return res_json.get("result", {})

    async def send_document(
        self,
        chat_id: int,
        doc_path: Path,
        caption: str = "",
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=120.0) as client:
            with doc_path.open("rb") as f:
                files = {"document": (doc_path.name, f, "application/octet-stream")}
                data: dict[str, str] = {"chat_id": str(chat_id)}
                if caption:
                    data["caption"] = caption
                resp = await client.post(f"{self._base_url}/sendDocument", data=data, files=files)
                res_json = resp.json()
                if not resp.is_success or not res_json.get("ok"):
                    desc = res_json.get("description", f"HTTP {resp.status_code}")
                    raise TelegramAPIError(f"Telegram sendDocument failed: {desc}")
                return res_json.get("result", {})
