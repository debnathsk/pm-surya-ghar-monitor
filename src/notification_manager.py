"""Decide what to notify, then deliver it.

Split in two on purpose:

* :func:`plan_notifications` is pure. Given a check result, the stored state
  and the current time it returns the messages to send plus the state that
  should be persisted. Every rule in the notification matrix is testable here
  with no IO.
* :class:`NotificationManager` performs the delivery, keeping Telegram and
  WhatsApp fully independent so a failure in one cannot block the other.

The monitor persists the planned state *before* dispatching, so two
overlapping runs cannot both send the opening alert. See ``monitor.py``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Callable

from . import messages
from .models import CheckResult, PortalStatus
from .notification_channel import DeliveryResult
from .quiet_hours import QuietHours, is_quiet
from .state_manager import MonitorState
from .telegram_notifier import TelegramNotifier
from .whatsapp_notifier import WhatsAppNotifier


class NotificationEvent(str, Enum):
    INITIAL_STATUS = "initial_status"
    PERIODIC_UPDATE = "periodic_update"
    OPENING_ALERT = "opening_alert"
    CLOSING_ALERT = "closing_alert"
    FAILURE_ALERT = "failure_alert"
    RECOVERY = "recovery"
    BUILD_CHANGED = "build_changed"


@dataclass
class NotificationRules:
    periodic_interval_minutes: int = 30
    failure_threshold: int = 3
    failure_cooldown_minutes: int = 180
    notify_on_build_change: bool = True
    # How many times to send the Telegram opening alert. This is the single
    # most important message the monitor ever sends, so the shipped config
    # repeats it rather than risk one dropped notification being the only
    # one you see. Default here is 1 so existing NotificationRules objects
    # built without this argument (most tests) are unaffected; the real
    # production value (50) lives in config.py / settings.yaml.
    #
    # WhatsApp is deliberately NOT repeated: it is billed per message and
    # governed by Meta's template/quality policies, so sending it dozens of
    # times automatically risks the number being rate-limited or flagged.
    opening_alert_repeat_count: int = 1
    # Night mode. Disabled by default so existing rule objects are unaffected.
    # While quiet, routine messages are held; see plan_notifications.
    quiet_hours: QuietHours = field(default_factory=QuietHours)


@dataclass
class PlannedNotifications:
    """What this run should send. ``None`` means "send nothing on that channel"."""

    events: list[NotificationEvent] = field(default_factory=list)
    telegram_text: str | None = None
    telegram_repeat: int = 1
    whatsapp_verified_at: str | None = None

    @property
    def anything_to_send(self) -> bool:
        return self.telegram_text is not None or self.whatsapp_verified_at is not None


def _parse(moment: str | None) -> datetime | None:
    if not moment:
        return None
    try:
        return datetime.fromisoformat(moment)
    except ValueError:
        return None


def _minutes_since(moment: str | None, now: datetime) -> float | None:
    parsed = _parse(moment)
    if parsed is None:
        return None
    return (now - parsed).total_seconds() / 60.0


def plan_notifications(
    result: CheckResult,
    state: MonitorState,
    now: datetime,
    rules: NotificationRules,
) -> tuple[PlannedNotifications, MonitorState]:
    """Return the messages to send and the state to persist.

    ``state`` is not mutated; a copy is returned.
    """
    new_state = MonitorState.from_dict(state.to_dict())
    plan = PlannedNotifications()
    parts: list[str] = []

    # Night mode holds routine messages. "Held" is not "lost": while quiet the
    # planner still records facts (status, failure counter, last successful
    # check) but does not advance a notification timestamp, so the first run
    # after the window sends what was held. Never held: the opening alert and
    # its WhatsApp retry, and the first-run confirmation.
    quiet = is_quiet(now, rules.quiet_hours)

    if result.status is PortalStatus.UNKNOWN:
        _plan_unknown(result, new_state, now, rules, plan, parts, quiet)
    else:
        _plan_known(result, state, new_state, now, rules, plan, parts, quiet)

    if parts:
        plan.telegram_text = "\n\n".join(parts)
    new_state.last_evidence = result.evidence
    return plan, new_state


def _plan_unknown(
    result: CheckResult,
    new_state: MonitorState,
    now: datetime,
    rules: NotificationRules,
    plan: PlannedNotifications,
    parts: list[str],
    quiet: bool,
) -> None:
    """UNKNOWN never changes the confirmed status and never reaches WhatsApp."""
    new_state.consecutive_failures += 1

    if new_state.consecutive_failures < rules.failure_threshold:
        return

    if quiet:
        # Held, not dropped: last_error_alert_at stays unset, so the first
        # failing run after the window raises the alert.
        return

    since_last_alert = _minutes_since(new_state.last_error_alert_at, now)
    if since_last_alert is not None and since_last_alert < rules.failure_cooldown_minutes:
        return

    plan.events.append(NotificationEvent.FAILURE_ALERT)
    parts.append(
        messages.failure_alert(
            now, new_state.consecutive_failures, result.evidence,
            rules.failure_cooldown_minutes,
        )
    )
    new_state.last_error_alert_at = now.isoformat()


def _plan_known(
    result: CheckResult,
    old_state: MonitorState,
    new_state: MonitorState,
    now: datetime,
    rules: NotificationRules,
    plan: PlannedNotifications,
    parts: list[str],
    quiet: bool,
) -> None:
    status = result.status.value
    previous = old_state.last_status
    interval = rules.periodic_interval_minutes

    recovered = old_state.last_error_alert_at is not None
    new_state.consecutive_failures = 0
    # Keep the marker while the recovery notice is held, or it is lost.
    if not (quiet and recovered):
        new_state.last_error_alert_at = None
    new_state.last_successful_check_at = now.isoformat()
    new_state.last_status = status

    if previous is None:
        # First confirmed reading ever.
        new_state.last_status_since = now.isoformat()
        new_state.last_periodic_notification_at = now.isoformat()
        if result.status is PortalStatus.OPEN:
            _arm_opening_alert(result, new_state, now, plan, parts, rules)
        else:
            plan.events.append(NotificationEvent.INITIAL_STATUS)
            parts.append(messages.initial_status(now, status, result.evidence, interval))

    elif status != previous:
        new_state.last_status_since = now.isoformat()
        if result.status is PortalStatus.OPEN:
            new_state.last_periodic_notification_at = now.isoformat()
            # Reopened: the opening alert supersedes any closing alert still owed.
            new_state.close_alert_pending = False
            _arm_opening_alert(result, new_state, now, plan, parts, rules)
        else:
            # A later reopening must be able to alert again, and a queued
            # "it opened" message must not arrive after it closed. These are
            # facts about the portal, so they are recorded even while quiet.
            new_state.open_alert_episode = None
            new_state.whatsapp_open_alert_pending = False
            if quiet:
                # Held, but owed: delivered by the first run after the window.
                new_state.close_alert_pending = True
            else:
                new_state.close_alert_pending = False
                new_state.last_periodic_notification_at = now.isoformat()
                plan.events.append(NotificationEvent.CLOSING_ALERT)
                parts.append(messages.closing_alert(now, result.evidence))
                new_state.last_close_alert_at = now.isoformat()

    else:
        if result.status is PortalStatus.OPEN and new_state.whatsapp_open_alert_pending:
            # Telegram already announced the opening; only the critical
            # WhatsApp leg still needs delivering.
            plan.whatsapp_verified_at = messages.format_timestamp(now)

        if recovered and not quiet:
            plan.events.append(NotificationEvent.RECOVERY)
            parts.append(messages.recovery(now, status))

        owed_close = (
            old_state.close_alert_pending
            and result.status is PortalStatus.CLOSED
            and not quiet
        )
        if owed_close:
            # Report when the portal actually closed, not when we got around to
            # saying so, and let this message stand in for the status update.
            closed_at = _parse(old_state.last_status_since) or now
            plan.events.append(NotificationEvent.CLOSING_ALERT)
            parts.append(messages.closing_alert(closed_at, result.evidence))
            new_state.close_alert_pending = False
            new_state.last_close_alert_at = now.isoformat()
            new_state.last_periodic_notification_at = now.isoformat()

        since_last = _minutes_since(old_state.last_periodic_notification_at, now)
        if not quiet and not owed_close and (since_last is None or since_last >= interval):
            plan.events.append(NotificationEvent.PERIODIC_UPDATE)
            body = (
                messages.open_status(now, result.evidence, interval)
                if result.status is PortalStatus.OPEN
                else messages.closed_status(now, result.evidence, interval)
            )
            parts.append(body)
            new_state.last_periodic_notification_at = now.isoformat()

    _plan_build_change(result, old_state, new_state, now, rules, plan, parts, quiet)


def _arm_opening_alert(
    result: CheckResult,
    new_state: MonitorState,
    now: datetime,
    plan: PlannedNotifications,
    parts: list[str],
    rules: NotificationRules,
) -> None:
    """Raise the critical alert, unless this open episode was already announced."""
    if new_state.open_alert_episode:
        return
    plan.events.append(NotificationEvent.OPENING_ALERT)
    parts.append(messages.opening_alert(now, result.evidence))
    plan.telegram_repeat = max(1, rules.opening_alert_repeat_count)
    plan.whatsapp_verified_at = messages.format_timestamp(now)
    new_state.last_open_alert_at = now.isoformat()
    new_state.open_alert_episode = f"{now.isoformat()}-{uuid.uuid4().hex[:8]}"
    new_state.whatsapp_open_alert_pending = True


def _plan_build_change(
    result: CheckResult,
    old_state: MonitorState,
    new_state: MonitorState,
    now: datetime,
    rules: NotificationRules,
    plan: PlannedNotifications,
    parts: list[str],
    quiet: bool,
) -> None:
    current = result.evidence.get("build_fingerprint")
    if not current:
        return

    previous = old_state.last_build_fingerprint
    announce = (
        previous is not None
        and previous != current
        and rules.notify_on_build_change
    )
    if announce and quiet:
        # Held: leave the old fingerprint so the first run after the window
        # still sees a change and announces it.
        return

    new_state.last_build_fingerprint = current
    if not announce:
        return

    plan.events.append(NotificationEvent.BUILD_CHANGED)
    parts.append(messages.build_changed(now, previous, current))


@dataclass
class DispatchReport:
    telegram: DeliveryResult | None = None
    whatsapp: DeliveryResult | None = None

    @property
    def critical_alert_failed(self) -> bool:
        return self.whatsapp is not None and not (self.whatsapp.ok or self.whatsapp.skipped)

    def as_dict(self) -> dict[str, Any]:
        def render(r: DeliveryResult | None) -> dict[str, Any] | None:
            return None if r is None else {
                "ok": r.ok, "skipped": r.skipped, "attempts": r.attempts, "detail": r.detail
            }

        return {"telegram": render(self.telegram), "whatsapp": render(self.whatsapp)}


class NotificationManager:
    """Delivers a plan. The two channels are completely independent."""

    def __init__(
        self,
        telegram: TelegramNotifier,
        whatsapp: WhatsAppNotifier,
        telegram_enabled: bool = True,
        whatsapp_enabled: bool = True,
        repeat_delay_seconds: float = 1.0,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        self._telegram = telegram
        self._whatsapp = whatsapp
        self._telegram_enabled = telegram_enabled
        self._whatsapp_enabled = whatsapp_enabled
        self._repeat_delay_seconds = repeat_delay_seconds
        if sleeper is None:
            import time

            sleeper = time.sleep
        self._sleep = sleeper

    def dispatch(self, plan: PlannedNotifications) -> DispatchReport:
        report = DispatchReport()

        if plan.telegram_text is not None:
            if self._telegram_enabled:
                report.telegram = self._send_telegram(plan.telegram_text, plan.telegram_repeat)
            else:
                report.telegram = DeliveryResult(
                    ok=False, detail="Telegram disabled in configuration", skipped=True
                )

        # Deliberately after Telegram and in its own try: a WhatsApp outage
        # must never prevent the Telegram alert, and vice versa.
        if plan.whatsapp_verified_at is not None:
            if self._whatsapp_enabled:
                try:
                    report.whatsapp = self._whatsapp.send_opening_alert(
                        plan.whatsapp_verified_at
                    )
                except Exception as exc:  # noqa: BLE001 - never let this escape
                    report.whatsapp = DeliveryResult(
                        ok=False, detail=f"unhandled WhatsApp error: {type(exc).__name__}"
                    )
            else:
                report.whatsapp = DeliveryResult(
                    ok=False, detail="WhatsApp disabled in configuration", skipped=True
                )

        return report

    def _send_telegram(self, text: str, repeat: int) -> DeliveryResult:
        """Send once, or several times for redundancy on the opening alert.

        A single send returns its DeliveryResult unmodified, so every other
        message type (periodic updates, closing alerts, failure alerts)
        behaves exactly as before. Repeats are paced with a delay between
        sends to stay well clear of Telegram's per-chat flood limits; each
        individual send still has its own retry/backoff inside
        TelegramNotifier for transient failures.

        The aggregate is "ok" if at least one repeat got through: the point
        of repeating is redundancy, so one delivered message means you were
        actually notified, and the run should not be flagged as a failure.
        """
        repeat = max(1, repeat)
        if repeat == 1:
            return self._telegram.send(text)

        successes = 0
        total_attempts = 0
        last_failure_detail = ""

        for attempt in range(repeat):
            result = self._telegram.send(text)
            total_attempts += result.attempts
            if result.ok:
                successes += 1
            elif result.detail:
                last_failure_detail = result.detail
            if attempt < repeat - 1:
                self._sleep(self._repeat_delay_seconds)

        detail = f"delivered {successes}/{repeat} times"
        if successes < repeat and last_failure_detail:
            detail += f"; last failure: {last_failure_detail}"
        return DeliveryResult(ok=successes > 0, detail=detail, attempts=total_attempts)
