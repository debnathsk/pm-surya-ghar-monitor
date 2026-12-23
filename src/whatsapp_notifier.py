"""Meta WhatsApp Cloud API channel - the single critical alert only.

This channel fires for exactly one event: the portal transitioning to OPEN.
Nothing else reaches WhatsApp, because business-initiated messages cost money
and need a pre-approved template.

On templates: outside a 24-hour customer service window, Meta only allows
template messages. The template body is fixed at approval time and only its
``{{1}}``-style placeholders can vary, so the message text lives in your Meta
Business account, not in this file. ``docs/whatsapp-template.md`` has the exact
body to submit.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from .notification_channel import DeliveryResult, RetryingSender, redact

GRAPH_API = "https://graph.facebook.com"
GRAPH_VERSION = "v21.0"

# Meta error codes meaning "the template is missing, unapproved, or mismatched".
TEMPLATE_ERRORS = frozenset({132000, 132001, 132005, 132007, 132012, 132015, 132016, 132068})

# Mirrors the approved template body in docs/whatsapp-template.md.
PLAIN_TEXT_FALLBACK = (
    "\U0001f6a8 *PM SURYA GHAR: APPLICATIONS OPEN* \U0001f6a8\n\n"
    "THE PORTAL IS NOW ACCEPTING *NEW CONSUMER APPLICATIONS*.\n\n"
    "VERIFIED: {timestamp}\n\n"
    "*APPLY NOW \u2014 SLOTS ARE LIMITED.*\n\n"
    "https://pmsuryaghar.gov.in/"
)


class WhatsAppNotifier:
    def __init__(
        self,
        access_token: str,
        phone_number_id: str,
        recipient_number: str,
        template_name: str = "pmsg_applications_open",
        template_language: str = "en",
        session: Any | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        max_attempts: int = 3,
        base_delay: float = 2.0,
        timeout: int = 30,
        allow_plain_text_fallback: bool = True,
        graph_version: str = GRAPH_VERSION,
    ) -> None:
        self._token = access_token
        self._phone_number_id = phone_number_id
        self._recipient = recipient_number
        self.template_name = template_name
        self.template_language = template_language
        self.allow_plain_text_fallback = allow_plain_text_fallback
        self._graph_version = graph_version
        self._sender = RetryingSender(
            session=session,
            sleeper=sleeper,
            max_attempts=max_attempts,
            base_delay=base_delay,
            timeout=timeout,
        )

    @property
    def configured(self) -> bool:
        return bool(self._token and self._phone_number_id and self._recipient)

    @property
    def _url(self) -> str:
        return f"{GRAPH_API}/{self._graph_version}/{self._phone_number_id}/messages"

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

    @property
    def _redactions(self) -> tuple[str, ...]:
        return (self._token, self._recipient, self._phone_number_id)

    def send_opening_alert(self, verified_at: str) -> DeliveryResult:
        """Send the one message this channel exists for."""
        if not self.configured:
            return DeliveryResult.not_configured("WhatsApp")

        result, response = self._sender.post(
            self._url, self._template_payload(verified_at), self._headers, self._redactions
        )
        if result.ok:
            return result

        if self.allow_plain_text_fallback and _is_template_problem(response):
            fallback, _ = self._sender.post(
                self._url,
                self._text_payload(verified_at),
                self._headers,
                self._redactions,
            )
            if fallback.ok:
                fallback.detail = (
                    "template rejected, delivered as plain text "
                    "(only possible inside a 24-hour customer service window)"
                )
                return fallback
            fallback.detail = redact(
                f"template failed ({result.detail}); plain text also failed "
                f"({fallback.detail})",
                self._redactions,
            )
            return fallback

        result.detail = redact(result.detail, self._redactions)
        return result

    # -- payloads ----------------------------------------------------------

    def _template_payload(self, verified_at: str) -> dict[str, Any]:
        return {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": self._recipient,
            "type": "template",
            "template": {
                "name": self.template_name,
                "language": {"code": self.template_language},
                "components": [
                    {
                        "type": "body",
                        "parameters": [{"type": "text", "text": verified_at}],
                    }
                ],
            },
        }

    def _text_payload(self, verified_at: str) -> dict[str, Any]:
        return {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": self._recipient,
            "type": "text",
            "text": {
                "preview_url": True,
                "body": PLAIN_TEXT_FALLBACK.format(timestamp=verified_at),
            },
        }


def _is_template_problem(response: Any) -> bool:
    if response is None:
        return False
    try:
        code = response.json().get("error", {}).get("code")
    except Exception:  # noqa: BLE001
        return False
    return code in TEMPLATE_ERRORS
