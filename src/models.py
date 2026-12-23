"""Shared data types for the PM Surya Ghar availability monitor.

These are deliberately plain dataclasses so that every layer above
``website_checker`` can be tested without a browser or a network.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class PortalStatus(str, Enum):
    """The three monitoring states.

    UNKNOWN is never collapsed into OPEN or CLOSED. It means "the portal's
    stance on new consumer applications could not be established this run".
    """

    OPEN = "OPEN"
    CLOSED = "CLOSED"
    UNKNOWN = "UNKNOWN"


@dataclass
class HostObservation:
    """What a single page load yielded.

    ``marquee_texts``   every <marquee> rendered in the site header
    ``menu_items``      top-level navigation labels that rendered
    ``announcements``   the announcements API payload the page itself fetched
    ``dashboard``       the scheme counters the page itself fetched
    ``form_markers``    presence flags for the registration entry form
    """

    reachable: bool
    error: str | None = None
    url: str = ""
    http_status: int | None = None
    marquee_texts: list[str] = field(default_factory=list)
    menu_items: list[str] = field(default_factory=list)
    announcements: list[str] = field(default_factory=list)
    dashboard: dict[str, Any] = field(default_factory=dict)
    form_markers: dict[str, bool] = field(default_factory=dict)
    build_fingerprint: str | None = None


@dataclass
class Observation:
    """One full monitoring sweep: the public site plus the consumer entry point."""

    checked_at: str
    home: HostObservation
    consumer: HostObservation

    @property
    def ok(self) -> bool:
        return self.home.reachable and self.consumer.reachable


@dataclass
class CheckResult:
    """A status decision plus the evidence that produced it."""

    status: PortalStatus
    confidence: float
    evidence: dict[str, Any] = field(default_factory=dict)
    checked_at: str = ""

    def summary(self) -> str:
        return f"{self.status.value} (confidence {self.confidence:.2f})"
