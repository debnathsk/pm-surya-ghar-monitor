"""Decide OPEN / CLOSED / UNKNOWN from a rendered observation of the portal.

Design rule that everything here serves: **OPEN requires positive evidence.**

A blank page, a WAF block, a redesign that breaks a selector, or an API that
changed shape all produce UNKNOWN, because the sanity markers below must be
*found* before OPEN becomes reachable. The failure mode of a UI change is
therefore "unexpected state", never "applications have opened".
"""

from __future__ import annotations

import re
from typing import Any

from .models import CheckResult, HostObservation, Observation, PortalStatus

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

# Each pattern must tie a closure word to *new applications* specifically.
# "New vendor registration ... has been closed" must not match: vendor
# onboarding being shut says nothing about consumer application intake.
CLOSURE_PATTERNS: tuple[str, ...] = (
    r"portal is (now )?closed for accepting new application",
    r"closed for accepting (fresh |new )application",
    r"not accepting (any )?(fresh |new )(consumer )?application",
    r"new (consumer )?application(s)? (are |is |have been |has been )?(currently |temporarily )?(paused|suspended|stopped|closed|on hold)",
    r"(fresh |new )application(s)? (are |is )?(currently |temporarily )?(not being accepted|unavailable)",
    r"registration(s)? (for new applicants )?(are|is) (closed|paused|suspended)",
    r"once the slots are available",
)

# Navigation labels that prove the shared site header actually hydrated.
REQUIRED_MENU_ITEMS: tuple[str, ...] = ("consumer", "vendor", "discom")

# Presence flags the consumer registration entry form must all report.
REQUIRED_FORM_MARKERS: tuple[str, ...] = (
    "apply_heading",
    "mobile_input",
    "captcha_image",
    "verify_button",
)


def normalise(text: str) -> str:
    """Strip markup, collapse whitespace, lowercase. Used for all text matching."""
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", text or "")).strip().lower()


class AvailabilityDetector:
    """Turns an :class:`Observation` into a :class:`CheckResult`."""

    def __init__(self, closure_patterns: tuple[str, ...] = CLOSURE_PATTERNS) -> None:
        self._patterns = [re.compile(p) for p in closure_patterns]

    # -- closure signals ---------------------------------------------------

    def _match_closure(self, texts: list[str]) -> list[str]:
        """Return the original texts that assert a closure of new applications."""
        hits = []
        for text in texts:
            flat = normalise(text)
            if any(p.search(flat) for p in self._patterns):
                hits.append(text)
        return hits

    @staticmethod
    def _announcements(obs: Observation) -> list[str]:
        """Both hosts fetch the same feed; prefer the homepage's copy.

        A degraded render on one host should not cost us the signal entirely.
        """
        return obs.home.announcements or obs.consumer.announcements

    def _closure_signals(self, obs: Observation) -> tuple[list[str], list[str]]:
        """Collect closure evidence from each independent channel.

        The channels are genuinely independent: the marquee is compiled into
        the Angular bundle (changing it needs a front end redeploy) while the
        announcements feed is admin-editable content.
        """
        signals: list[str] = []
        matched: list[str] = []

        for name, texts in (
            ("home_marquee", obs.home.marquee_texts),
            ("consumer_marquee", obs.consumer.marquee_texts),
            ("announcements", self._announcements(obs)),
        ):
            hits = self._match_closure(texts)
            if hits:
                signals.append(name)
                matched.extend(hits)

        return signals, matched

    # -- sanity markers ----------------------------------------------------

    @staticmethod
    def _menu_rendered(host: HostObservation) -> bool:
        labels = {normalise(item) for item in host.menu_items}
        return all(
            any(required in label for label in labels) for required in REQUIRED_MENU_ITEMS
        )

    @staticmethod
    def _counters_sane(host: HostObservation) -> bool:
        value = host.dashboard.get("applicationCount")
        return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0

    @staticmethod
    def _form_complete(host: HostObservation) -> bool:
        return all(host.form_markers.get(marker) is True for marker in REQUIRED_FORM_MARKERS)

    def _missing_markers(self, obs: Observation) -> list[str]:
        missing = []
        if not obs.home.reachable:
            missing.append("home_reachable")
        if not obs.consumer.reachable:
            missing.append("consumer_reachable")
        if not self._menu_rendered(obs.home):
            missing.append("home_menu_rendered")
        if not self._announcements(obs):
            missing.append("announcements_present")
        if not self._counters_sane(obs.home):
            missing.append("dashboard_counters")
        if not self._form_complete(obs.consumer):
            missing.append("registration_form_complete")
        return missing

    # -- decision ----------------------------------------------------------

    def evaluate(self, obs: Observation) -> CheckResult:
        closure_signals, matched = self._closure_signals(obs)
        missing = self._missing_markers(obs)

        evidence: dict[str, Any] = {
            "closure_signals": closure_signals,
            "matched_text": matched,
            "missing_markers": missing,
            "home_reachable": obs.home.reachable,
            "consumer_reachable": obs.consumer.reachable,
            "home_error": obs.home.error,
            "consumer_error": obs.consumer.error,
            "announcements_count": len(self._announcements(obs)),
            "registration_form_complete": self._form_complete(obs.consumer),
            "menu_rendered": self._menu_rendered(obs.home),
            "build_fingerprint": obs.home.build_fingerprint,
            "application_count": obs.home.dashboard.get("applicationCount"),
            "installation_count": obs.home.dashboard.get("installationCount"),
            "household_count": obs.home.dashboard.get("houseHoldNumber"),
        }

        # An explicit closure notice is conclusive even if rendering is degraded:
        # the portal told us its stance in words.
        if closure_signals:
            confidence = 1.0 if len(closure_signals) >= 2 else 0.75
            return CheckResult(PortalStatus.CLOSED, confidence, evidence, obs.checked_at)

        # No closure notice. OPEN is only permissible when every marker proving
        # we actually looked at a working portal is present.
        if missing:
            return CheckResult(PortalStatus.UNKNOWN, 0.0, evidence, obs.checked_at)

        return CheckResult(PortalStatus.OPEN, 1.0, evidence, obs.checked_at)
