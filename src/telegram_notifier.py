"""Telegram Bot API channel - the primary notification path.

Telegram carries everything: the initial status, the 30-minute updates, both
status transitions, the front end redeploy heads-up, and monitoring failure
alerts. It is free and has no template approval process, which is why it is
primary and WhatsApp is reserved for the single critical alert.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from .notification_channel import DeliveryResult, RetryingSender, redact

TELEGRAM_API = "https://api.telegram.org"


class TelegramNotifier:
    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        session: Any | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        max_attempts: int = 3,
        base_delay: float = 2.0,
        timeout: int = 30,
        parse_mode: str | None = None,
        disable_web_page_preview: bool = False,
    ) -> None:
        self._token = bot_token
        self._chat_id = chat_id
        self.parse_mode = parse_mode
        self.disable_web_page_preview = disable_web_page_preview
        self._sender = RetryingSender(
            session=session,
            sleeper=sleeper,
            max_attempts=max_attempts,
            base_delay=base_delay,
            timeout=timeout,
        )

    @property
    def configured(self) -> bool:
        return bool(self._token and self._chat_id)

    def send(self, text: str) -> DeliveryResult:
        if not self.configured:
            return DeliveryResult.not_configured("Telegram")

        payload: dict[str, Any] = {
            "chat_id": self._chat_id,
            "text": text,
            "disable_web_page_preview": self.disable_web_page_preview,
        }
        if self.parse_mode:
            payload["parse_mode"] = self.parse_mode

        result, _ = self._sender.post(
            f"{TELEGRAM_API}/bot{self._token}/sendMessage",
            payload,
            redactions=(self._token, self._chat_id),
            retry_after_from=_retry_after,
        )
        if not result.ok and result.detail:
            result.detail = redact(result.detail, (self._token, self._chat_id))
        return result


def _retry_after(response: Any) -> float | None:
    """Telegram returns the required wait in ``parameters.retry_after`` on 429."""
    if response.status_code != 429:
        return None
    try:
        value = response.json().get("parameters", {}).get("retry_after")
    except Exception:  # noqa: BLE001
        return None
    return float(value) if isinstance(value, (int, float)) else None
