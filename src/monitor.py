"""Orchestrates one monitoring run, and provides the CLI entry point.

Order of operations matters here. The planned state is persisted with a
compare-and-swap **before** any message is dispatched. If another overlapping
run has already claimed this check, our write loses and we send nothing. That
is what makes a duplicate opening alert structurally impossible rather than
merely unlikely.

The one thing a claim-first design can lose is a message whose send fails
after the claim succeeded. For the critical WhatsApp alert that is handled
explicitly: ``whatsapp_open_alert_pending`` stays set until a send succeeds,
so the next run retries it without resending the Telegram message.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from .availability_detector import AvailabilityDetector
from .config import Credentials, Settings
from .logger import configure, get_logger, now_ist
from .models import CheckResult, Observation, PortalStatus
from .notification_manager import (
    DispatchReport,
    NotificationManager,
    NotificationRules,
    PlannedNotifications,
    plan_notifications,
)
from .state_manager import (
    ConcurrentUpdateError,
    GitHubContentsStateStore,
    LocalFileStateStore,
    MonitorState,
    StateStoreError,
)
from .telegram_notifier import TelegramNotifier
from .website_checker import WebsiteChecker
from .whatsapp_notifier import WhatsAppNotifier

log = get_logger("monitor")


@dataclass
class RunReport:
    status: PortalStatus = PortalStatus.UNKNOWN
    confidence: float = 0.0
    events: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    dispatch: DispatchReport | None = None
    state_written: bool = False
    aborted_reason: str | None = None
    store_error: str | None = None

    @property
    def delivery_failed(self) -> bool:
        if self.dispatch is None:
            return False
        for result in (self.dispatch.telegram, self.dispatch.whatsapp):
            if result is not None and not (result.ok or result.skipped):
                return True
        return False

    @property
    def exit_code(self) -> int:
        """Non-zero marks the workflow run red.

        UNKNOWN on its own is not a failure - the portal being briefly
        unreachable is normal and already produces a Telegram alert after the
        threshold. A delivery or storage failure *is* a failure, because the
        monitor itself is broken and you would otherwise never know.
        """
        if self.store_error or self.delivery_failed:
            return 1
        return 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "confidence": self.confidence,
            "events": self.events,
            "state_written": self.state_written,
            "aborted_reason": self.aborted_reason,
            "store_error": self.store_error,
            "dispatch": None if self.dispatch is None else self.dispatch.as_dict(),
            "evidence": self.evidence,
        }


class Monitor:
    def __init__(
        self,
        settings: Settings,
        checker: Any,
        notifications: NotificationManager,
        store: Any,
        clock: Callable[[], datetime] = now_ist,
        sleeper: Callable[[float], None] | None = None,
        detector: AvailabilityDetector | None = None,
    ) -> None:
        self.settings = settings
        self.checker = checker
        self.notifications = notifications
        self.store = store
        self.clock = clock
        self.detector = detector or AvailabilityDetector()
        if sleeper is None:
            import time

            sleeper = time.sleep
        self._sleep = sleeper

    @property
    def _rules(self) -> NotificationRules:
        return NotificationRules(
            periodic_interval_minutes=self.settings.telegram.periodic_interval_minutes,
            failure_threshold=self.settings.monitoring.failure_threshold,
            failure_cooldown_minutes=self.settings.telegram.failure_cooldown_minutes,
            notify_on_build_change=self.settings.telegram.notify_on_build_change,
            opening_alert_repeat_count=self.settings.telegram.opening_alert_repeat_count,
            quiet_hours=self.settings.telegram.quiet_window(),
        )

    # -- the run -----------------------------------------------------------

    def run_once(self) -> RunReport:
        now = self.clock()
        report = RunReport()

        try:
            state, revision = self.store.read()
        except StateStoreError as exc:
            log.error("could not read monitoring state: %s", exc)
            report.store_error = str(exc)
            return report

        result = self._check(state)
        report.status = result.status
        report.confidence = result.confidence
        report.evidence = result.evidence
        log.info("portal status: %s", result.summary())

        plan, new_state = plan_notifications(result, state, now, self._rules)
        report.events = [event.value for event in plan.events]

        if not plan.anything_to_send:
            report.state_written = self._persist_quietly(new_state, revision)
            return report

        # Claim before sending: whoever wins this write owns these messages.
        try:
            revision = self.store.write(new_state, revision)
            report.state_written = True
        except ConcurrentUpdateError as exc:
            log.warning("another run claimed this check, sending nothing: %s", exc)
            report.aborted_reason = f"concurrent update: {exc}"
            return report
        except StateStoreError as exc:
            log.error("could not claim monitoring state, sending nothing: %s", exc)
            report.store_error = str(exc)
            return report

        log.info("dispatching: %s", ", ".join(report.events) or "nothing")
        report.dispatch = self.notifications.dispatch(plan)
        self._settle_critical_alert(plan, report, new_state, revision, now)
        return report

    # -- helpers -----------------------------------------------------------

    def _check(self, state: MonitorState) -> CheckResult:
        observation: Observation = self.checker.observe()
        result = self.detector.evaluate(observation)

        if not self._needs_confirmation(result, state):
            return result

        log.info("candidate OPEN detected, re-verifying with a second page load")
        self._sleep(self.settings.monitoring.reverify_delay_seconds)
        second = self.detector.evaluate(self.checker.observe())

        if second.status is PortalStatus.OPEN:
            second.evidence["reverified"] = True
            return second

        log.warning(
            "re-verification disagreed (%s), reporting UNKNOWN instead of OPEN",
            second.status.value,
        )
        evidence = dict(second.evidence)
        evidence["reverification_failed"] = True
        evidence["first_reading"] = PortalStatus.OPEN.value
        evidence["second_reading"] = second.status.value
        return CheckResult(PortalStatus.UNKNOWN, 0.0, evidence, result.checked_at)

    def _needs_confirmation(self, result: CheckResult, state: MonitorState) -> bool:
        """Only confirm a *new* opening; re-confirming a known OPEN is wasted work."""
        return (
            result.status is PortalStatus.OPEN
            and self.settings.monitoring.reverify_open
            and state.last_status != PortalStatus.OPEN.value
        )

    def _persist_quietly(self, state: MonitorState, revision: str | None) -> bool:
        """Record counters and timestamps even when there is nothing to send."""
        try:
            self.store.write(state, revision)
            return True
        except ConcurrentUpdateError as exc:
            log.info("state already updated by another run, nothing to send anyway: %s", exc)
        except StateStoreError as exc:
            log.error("could not write monitoring state: %s", exc)
        return False

    def _settle_critical_alert(
        self,
        plan: PlannedNotifications,
        report: RunReport,
        state: MonitorState,
        revision: str | None,
        now: datetime,
    ) -> None:
        """Clear the pending flag only once WhatsApp actually accepted it."""
        if plan.whatsapp_verified_at is None or report.dispatch is None:
            return

        outcome = report.dispatch.whatsapp
        if outcome is None:
            return

        if outcome.ok or outcome.skipped:
            state.whatsapp_open_alert_pending = False
            state.whatsapp_open_alert_sent_at = now.isoformat() if outcome.ok else None
        else:
            log.warning("critical WhatsApp alert failed, leaving it queued for retry")
            state.whatsapp_open_alert_pending = True

        try:
            self.store.write(state, revision)
        except (ConcurrentUpdateError, StateStoreError) as exc:
            log.warning("could not record WhatsApp delivery outcome: %s", exc)


# -- wiring ------------------------------------------------------------------


def build_store(settings: Settings, credentials: Credentials):
    if settings.state.backend == "local":
        return LocalFileStateStore(settings.state.local_path)

    if not credentials.github_token:
        raise StateStoreError(
            "state backend is 'github' but no GITHUB_TOKEN / GITHUB_STATE_TOKEN "
            "is set. Give the workflow 'permissions: contents: write', or set "
            "state.backend to 'local' for an offline run."
        )
    if not credentials.github_repository:
        raise StateStoreError(
            "state backend is 'github' but GITHUB_REPOSITORY is not set "
            "(expected 'owner/repo')."
        )
    return GitHubContentsStateStore(
        repo=credentials.github_repository,
        branch=settings.state.branch,
        path=settings.state.path,
        token=credentials.github_token,
        timeout=settings.monitoring.request_timeout_seconds,
    )


def build_monitor(settings: Settings, credentials: Credentials) -> Monitor:
    telegram = TelegramNotifier(
        bot_token=credentials.telegram_bot_token,
        chat_id=credentials.telegram_chat_id,
        timeout=settings.monitoring.request_timeout_seconds,
        disable_web_page_preview=False,
    )
    whatsapp = WhatsAppNotifier(
        access_token=credentials.whatsapp_access_token,
        phone_number_id=credentials.whatsapp_phone_number_id,
        recipient_number=credentials.whatsapp_recipient_number,
        template_name=settings.whatsapp.template_name,
        template_language=settings.whatsapp.template_language,
        allow_plain_text_fallback=settings.whatsapp.allow_plain_text_fallback,
        timeout=settings.monitoring.request_timeout_seconds,
    )
    # A silently unconfigured channel is worse than a loud one: you would
    # believe you are being monitored while no message could ever arrive.
    if settings.telegram.enabled and not telegram.configured:
        log.warning(
            "Telegram is enabled but TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are "
            "not set - no status messages can be delivered."
        )
    if settings.whatsapp.enabled and not whatsapp.configured:
        log.warning(
            "WhatsApp is enabled but its credentials are not set - the critical "
            "opening alert will only reach Telegram."
        )

    store = build_store(settings, credentials)
    if isinstance(store, GitHubContentsStateStore):
        store.ensure_branch()

    return Monitor(
        settings=settings,
        checker=WebsiteChecker(settings.monitoring),
        notifications=NotificationManager(
            telegram,
            whatsapp,
            telegram_enabled=settings.telegram.enabled,
            whatsapp_enabled=settings.whatsapp.enabled,
            repeat_delay_seconds=settings.telegram.opening_alert_repeat_delay_seconds,
        ),
        store=store,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check whether the PM Surya Ghar portal is accepting new applications."
    )
    parser.add_argument("--config", help="path to settings.yaml")
    parser.add_argument(
        "--state-backend", choices=["github", "local"],
        help="override the configured state backend",
    )
    parser.add_argument(
        "--check-only", action="store_true",
        help="report the status without touching state or sending notifications",
    )
    args = parser.parse_args(argv)

    settings = Settings.load(args.config)
    if args.state_backend:
        settings.state.backend = args.state_backend
    credentials = Credentials.from_env()
    configure(settings.logging.level, credentials.secret_values())

    if args.check_only:
        observation = WebsiteChecker(settings.monitoring).observe()
        result = AvailabilityDetector().evaluate(observation)
        print(json.dumps({
            "status": result.status.value,
            "confidence": result.confidence,
            "evidence": result.evidence,
        }, indent=2))
        return 0

    try:
        monitor = build_monitor(settings, credentials)
    except StateStoreError as exc:
        log.error("%s", exc)
        return 1

    report = monitor.run_once()
    print(json.dumps(report.as_dict(), indent=2, default=str))
    return report.exit_code


if __name__ == "__main__":
    sys.exit(main())
