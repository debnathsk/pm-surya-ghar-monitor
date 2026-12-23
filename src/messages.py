"""Human-readable notification bodies.

Kept separate from routing so the wording can change without touching the
rules that decide when something is sent.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

PORTAL_URL = "https://pmsuryaghar.gov.in/"
CONSUMER_URL = "https://consumer.pmsuryaghar.gov.in/consumer/#/login"


def format_timestamp(moment: datetime) -> str:
    """e.g. '23 Dec 2026, 10:05 IST'."""
    label = moment.strftime("%Z") or "IST"
    return f"{moment.strftime('%d %b %Y, %H:%M')} {label}"


def _counters(evidence: dict[str, Any]) -> str:
    applications = evidence.get("application_count")
    households = evidence.get("household_count")
    if not applications:
        return ""
    line = f"\nScheme counters: {applications:,} applications"
    if households:
        line += f", {households:,} households benefitted"
    return line + "\n"


def closed_status(now: datetime, evidence: dict[str, Any], next_update_minutes: int) -> str:
    return (
        "PM SURYA GHAR \u2013 APPLICATION STATUS\n\n"
        "Status: NOT ACCEPTING NEW APPLICATIONS\n\n"
        "The portal is currently not accepting fresh consumer registrations.\n"
        f"{_counters(evidence)}"
        f"\nLast checked: {format_timestamp(now)}\n"
        f"Next status update: {next_update_minutes} minutes."
    )


def open_status(now: datetime, evidence: dict[str, Any], next_update_minutes: int) -> str:
    return (
        "PM SURYA GHAR \u2013 APPLICATION STATUS\n\n"
        "Status: NEW APPLICATIONS OPEN\n\n"
        "The portal is still accepting new consumer applications.\n"
        f"{_counters(evidence)}"
        f"\nLast checked: {format_timestamp(now)}\n"
        f"Next status update: {next_update_minutes} minutes."
    )


def opening_alert(now: datetime, evidence: dict[str, Any]) -> str:
    signals = ", ".join(evidence.get("closure_signals") or []) or "none"
    return (
        "\U0001f6a8 PM SURYA GHAR \u2013 NEW APPLICATIONS OPEN!\n\n"
        "The official portal is now accepting NEW consumer applications.\n\n"
        "Status: OPEN\n"
        f"Verified at: {format_timestamp(now)}\n\n"
        "You can now proceed with your application.\n\n"
        "Official Portal:\n"
        f"{PORTAL_URL}\n\n"
        "Apply directly:\n"
        f"{CONSUMER_URL}\n\n"
        "Please verify your eligibility and complete your application as soon "
        "as possible.\n\n"
        f"\u2014\nDetection evidence: no closure notice on either host "
        f"(remaining closure signals: {signals}); registration form reachable; "
        f"front end build {evidence.get('build_fingerprint')}."
    )


def closing_alert(now: datetime, evidence: dict[str, Any]) -> str:
    matched = (evidence.get("matched_text") or [""])[0]
    return (
        "\u26a0\ufe0f PM SURYA GHAR \u2013 APPLICATIONS CLOSED AGAIN\n\n"
        "The portal has stopped accepting new consumer applications.\n\n"
        "Status: CLOSED\n"
        f"Detected at: {format_timestamp(now)}\n\n"
        f"Portal notice: {matched.strip()[:300]}"
    )


def initial_status(now: datetime, status: str, evidence: dict[str, Any],
                   next_update_minutes: int) -> str:
    body = (
        open_status(now, evidence, next_update_minutes)
        if status == "OPEN"
        else closed_status(now, evidence, next_update_minutes)
    )
    return "\u2705 PM Surya Ghar monitor is now running.\n\n" + body


def failure_alert(now: datetime, failures: int, evidence: dict[str, Any],
                  cooldown_minutes: int) -> str:
    reason = evidence.get("home_error") or evidence.get("consumer_error") or "unexpected content"
    missing = ", ".join(evidence.get("missing_markers") or []) or "none"
    return (
        "\u26d4 PM SURYA GHAR MONITOR \u2013 CHECKS FAILING\n\n"
        f"The portal status could not be determined {failures} times in a row.\n\n"
        "Status: UNKNOWN (this is NOT a change in application availability)\n"
        f"Reason: {reason}\n"
        f"Missing indicators: {missing}\n"
        f"At: {format_timestamp(now)}\n\n"
        f"Further failure alerts are suppressed for {cooldown_minutes} minutes."
    )


def recovery(now: datetime, status: str) -> str:
    return (
        "\u2705 PM SURYA GHAR MONITOR \u2013 CHECKS RECOVERED\n\n"
        f"Status readings are reliable again. Current status: {status}.\n"
        f"At: {format_timestamp(now)}"
    )


def build_changed(now: datetime, previous: str | None, current: str | None) -> str:
    return (
        "\u2139\ufe0f PM Surya Ghar portal front end was redeployed.\n\n"
        f"Build changed from {previous} to {current}.\n"
        f"At: {format_timestamp(now)}\n\n"
        "The closure banner is compiled into this bundle, so a redeploy is the "
        "only way it can be removed. This is a heads-up, not a status change \u2013 "
        "the status above still applies."
    )
