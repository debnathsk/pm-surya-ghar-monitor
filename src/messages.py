"""Human-readable notification bodies.

Kept separate from routing so the wording can change without touching the
rules that decide when something is sent.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

PORTAL_URL = "https://pmsuryaghar.gov.in/"
CONSUMER_URL = "https://consumer.pmsuryaghar.gov.in/consumer/#/login"


IST_OFFSET = timedelta(hours=5, minutes=30)


def format_timestamp(moment: datetime) -> str:
    """e.g. '23 Dec 2026, 10:05 IST'.

    A bare ``timezone(timedelta(hours=5, minutes=30))`` has no name, so
    ``%Z`` renders it as 'UTC+05:30'. Indian Standard Time is the only zone
    this monitor ever reports in, so name it explicitly.
    """
    if moment.utcoffset() == IST_OFFSET:
        label = "IST"
    else:
        label = moment.strftime("%Z") or moment.strftime("%z") or "UTC"
    return f"{moment.strftime('%d %b %Y, %H:%M')} {label}"


def _counters(evidence: dict[str, Any]) -> str:
    """The three scheme counters the portal's own homepage displays side by
    side: Total Application, Total RTS Installations, Household Benefitted.
    Labels match the portal's wording exactly, so this reads as "the same
    numbers you'd see on the site", not a paraphrase."""
    applications = evidence.get("application_count")
    installations = evidence.get("installation_count")
    households = evidence.get("household_count")
    if not applications:
        return ""
    lines = [f"Total Application: {applications:,}"]
    if installations:
        lines.append(f"Total RTS Installations: {installations:,}")
    if households:
        lines.append(f"Household Benefitted: {households:,}")
    return "\n" + "\n".join(lines) + "\n"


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
    """The one message that matters. Verdict first, link second, proof last.

    Deliberately short: this arrives as a lock screen notification, and the
    first two lines are all you may see before deciding to act.
    """
    return (
        "\U0001f6a8 PM SURYA GHAR: APPLICATIONS OPEN \U0001f6a8\n\n"
        "THE PORTAL IS NOW ACCEPTING NEW CONSUMER APPLICATIONS.\n\n"
        f"VERIFIED: {format_timestamp(now)}\n\n"
        "APPLY NOW \u2014 SLOTS ARE LIMITED:\n"
        f"{CONSUMER_URL}\n\n"
        f"Portal: {PORTAL_URL}\n"
        # Context, not action: kept below the verdict and the apply link so
        # the lock screen preview still leads with what to do.
        f"{_counters(evidence)}"
        f"\u2014\nProof: no closure notice on either host; registration form "
        f"live; build {evidence.get('build_fingerprint')}."
    )


def closing_alert(now: datetime, evidence: dict[str, Any]) -> str:
    matched = (evidence.get("matched_text") or [""])[0]
    return (
        "\u26a0\ufe0f PM SURYA GHAR \u2013 APPLICATIONS CLOSED AGAIN\n\n"
        "The portal has stopped accepting new consumer applications.\n\n"
        "Status: CLOSED\n"
        f"Detected at: {format_timestamp(now)}\n"
        f"{_counters(evidence)}\n"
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
