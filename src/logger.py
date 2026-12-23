"""Logging with credential scrubbing.

GitHub Actions masks registered secrets in its own output, but anything this
process prints could also end up in an artifact or a local terminal. The
filter here is a second line of defence that does not depend on the runner.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


class RedactingFilter(logging.Filter):
    """Replaces known secret values anywhere in a log record."""

    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        # Short values would cause absurd over-redaction of ordinary text.
        self._secrets = tuple(s for s in secrets if s and len(s) >= 6)

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        redacted = message
        for secret in self._secrets:
            redacted = redacted.replace(secret, "[redacted]")
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def configure(level: str = "INFO", secrets: tuple[str, ...] = ()) -> logging.Logger:
    root = logging.getLogger("pmsg")
    root.handlers.clear()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.propagate = False

    # stderr, not stdout: the workflow tees stdout into run-report.json and
    # parses it, so log lines on stdout would corrupt that artifact.
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    )
    handler.addFilter(RedactingFilter(secrets))
    root.addHandler(handler)
    return root


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"pmsg.{name}")


def now_ist() -> datetime:
    return datetime.now(IST)
