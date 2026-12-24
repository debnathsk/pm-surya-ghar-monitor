"""Night mode: a daily window in which routine notifications are held.

The window is expressed in Indian Standard Time, which is a fixed +05:30
offset (India does not observe daylight saving), so no timezone database is
needed. Start is inclusive and end is exclusive, and a window whose start is
later than its end wraps midnight: 23:00 to 08:00 covers 23:30 and 00:30.

Kept free of notification logic so the rule can be tested on its own.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _parse_time(value: object, name: str) -> time:
    """Parse strict 24-hour ``HH:MM``. Anything else is a loud error.

    A non-string is rejected on purpose: PyYAML reads an unquoted ``23:00`` as
    the integer 1380, and silently accepting that would leave night mode
    configured wrongly with no warning.
    """
    match = _HHMM.match(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError(
            f"invalid {name} time {value!r}: expected a quoted 24-hour 'HH:MM' string"
        )
    return time(int(match.group(1)), int(match.group(2)))


@dataclass(frozen=True)
class QuietHours:
    """A daily quiet window. Disabled unless explicitly enabled."""

    enabled: bool = False
    start: time = time(23, 0)
    end: time = time(8, 0)

    @classmethod
    def parse(cls, enabled: bool, start: str, end: str) -> QuietHours:
        return cls(
            enabled=bool(enabled),
            start=_parse_time(start, "quiet-hours start"),
            end=_parse_time(end, "quiet-hours end"),
        )


def is_quiet(now: datetime, window: QuietHours) -> bool:
    """True when ``now`` falls inside the window, judged in IST."""
    if not window.enabled or window.start == window.end:
        return False

    # A naive datetime would be read as the host machine's local time, so the
    # window would silently shift on any machine not set to IST. The monitor's
    # own clock is always aware; refuse anything else rather than guess.
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError(
            "is_quiet needs a timezone-aware datetime, got a naive one "
            f"({now.isoformat()}); a naive time would be read as the machine's "
            "local time"
        )

    local = now.astimezone(IST).time()
    if window.start < window.end:
        return window.start <= local < window.end
    return local >= window.start or local < window.end
