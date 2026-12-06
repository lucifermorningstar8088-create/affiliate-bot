"""Telegram reporting."""

from __future__ import annotations

import html
import logging
from typing import Any

import httpx

from app.config import Settings
from app.retry import is_retryable_http, response_error_message, retry_call

log = logging.getLogger(__name__)

MAX_MESSAGE = 3800


def escape(value: Any) -> str:
    return html.escape(str(value), quote=False)


def split_message(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.splitlines():
        if size + len(line) + 1 > limit and current:
            chunks.append("\n".join(current))
            current = []
            size = 0
        while len(line) > limit:
            chunks.append(line[:limit])
            line = line[limit:]
        current.append(line)
        size += len(line) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks


class TelegramClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    @property
    def configured(self) -> bool:
        return bool(self.settings.telegram_bot_token and self.settings.telegram_chat_id)

    def send_message(self, text: str, *, parse_mode: str = "HTML") -> dict[str, Any]:
        if not self.configured:
            log.warning("Telegram is not configured; message not sent")
            return {"status": "skipped", "reason": "missing credentials"}

        url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
        sent = 0
        for chunk in split_message(text):
            payload = {
                "chat_id": self.settings.telegram_chat_id,
                "text": chunk,
                "parse_mode": parse_mode,
                "disable_web_page_preview": True,
            }

            def _post(body: dict = payload) -> dict:
                with httpx.Client(timeout=self.settings.http_timeout_seconds) as client:
                    response = client.post(url, json=body)
                    if response.status_code >= 400:
                        raise httpx.HTTPStatusError(
                            f"Telegram {response.status_code}: {response_error_message(response)}",
                            request=response.request,
                            response=response,
                        )
                    return response.json()

            try:
                retry_call(
                    _post,
                    attempts=self.settings.max_retries,
                    base_seconds=self.settings.retry_base_seconds,
                    retry_on=is_retryable_http,
                    description="Telegram sendMessage",
                )
                sent += 1
            except Exception as exc:  # noqa: BLE001
                log.error("Telegram send failed: %s", exc)
                return {"status": "failed", "error": str(exc)[:300], "sent_chunks": sent}
        return {"status": "sent", "chunks": sent}

    def send_alert(self, title: str, message: str) -> dict[str, Any]:
        text = f"<b>{escape(title)}</b>\n\n{message}"
        return self.send_message(text)
