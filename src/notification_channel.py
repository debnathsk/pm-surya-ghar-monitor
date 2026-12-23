"""Shared retry/backoff plumbing for outbound notification channels.

Both channels follow the same contract: they never raise, they never put a
credential in a URL or in a returned message, and a failure in one tells the
caller nothing about the other.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable


@dataclass
class DeliveryResult:
    """Outcome of one notification attempt sequence.

    ``skipped`` means the channel was not configured, which is a normal state
    (for example WhatsApp before you have set up Meta) rather than a failure
    worth alerting about.
    """

    ok: bool
    detail: str = ""
    skipped: bool = False
    attempts: int = 0

    @classmethod
    def not_configured(cls, channel: str) -> DeliveryResult:
        return cls(ok=False, detail=f"{channel} is not configured", skipped=True)


# HTTP statuses where retrying cannot help: the request or the credential is
# wrong and will be wrong again in two seconds.
NON_RETRYABLE = frozenset({400, 401, 403, 404, 422})


class RetryingSender:
    """Posts a payload with exponential backoff, returning a DeliveryResult."""

    def __init__(
        self,
        session: Any | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        max_attempts: int = 3,
        base_delay: float = 2.0,
        timeout: int = 30,
    ) -> None:
        if session is None:
            import requests

            session = requests.Session()
        self._session = session
        self._sleep = sleeper
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.timeout = timeout

    def post(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
        redactions: tuple[str, ...] = (),
        retry_after_from: Callable[[Any], float | None] | None = None,
    ) -> tuple[DeliveryResult, Any | None]:
        """Returns the result and the final response object (None on exception)."""
        last_detail = "no attempt made"
        response = None

        for attempt in range(1, self.max_attempts + 1):
            try:
                response = self._session.post(
                    url, json=payload, headers=headers, timeout=self.timeout
                )
            except Exception as exc:  # noqa: BLE001 - any transport error is retryable
                response = None
                last_detail = f"{type(exc).__name__}: {exc}"
            else:
                if 200 <= response.status_code < 300:
                    return DeliveryResult(ok=True, attempts=attempt), response

                last_detail = f"HTTP {response.status_code}: {_body_excerpt(response)}"
                if response.status_code in NON_RETRYABLE:
                    return (
                        DeliveryResult(
                            ok=False, detail=redact(last_detail, redactions), attempts=attempt
                        ),
                        response,
                    )

            if attempt < self.max_attempts:
                delay = None
                if retry_after_from is not None and response is not None:
                    delay = retry_after_from(response)
                self._sleep(delay if delay is not None else self.base_delay * (2 ** (attempt - 1)))

        return (
            DeliveryResult(
                ok=False, detail=redact(last_detail, redactions), attempts=self.max_attempts
            ),
            response,
        )


def redact(text: str, secrets: tuple[str, ...]) -> str:
    """Remove credential values from anything we are about to log or return."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def _body_excerpt(response: Any, limit: int = 300) -> str:
    try:
        return (response.text or "")[:limit]
    except Exception:  # noqa: BLE001
        return "<unreadable body>"
