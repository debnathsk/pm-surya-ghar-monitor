"""Tests for notification routing, deduplication and failure cooldown.

Planning is a pure function of (check result, stored state, now), so each row
of the notification matrix is asserted directly with no IO at all.

    | Event                      | Telegram    | WhatsApp    |
    | Initial status CLOSED      | Yes         | No          |
    | CLOSED every 30 min        | Yes         | No          |
    | CLOSED -> OPEN             | Immediately | Immediately |
    | OPEN every 30 min          | Yes         | No          |
    | OPEN -> CLOSED             | Immediately | No          |
    | UNKNOWN                    | As needed   | No          |
    | Repeated failures          | Yes         | No          |
"""

from datetime import datetime, timedelta, timezone

import pytest

from src.models import CheckResult, PortalStatus
from src.notification_manager import (
    NotificationEvent,
    NotificationRules,
    plan_notifications,
)
from src.state_manager import MonitorState

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 23, 10, 0, 0, tzinfo=IST)
RULES = NotificationRules(
    periodic_interval_minutes=30,
    failure_threshold=3,
    failure_cooldown_minutes=180,
    notify_on_build_change=True,
)


def iso(moment: datetime) -> str:
    return moment.isoformat()


def result(status, **evidence):
    base = {"build_fingerprint": "main.AAA.js", "application_count": 9531102}
    base.update(evidence)
    return CheckResult(status=status, confidence=1.0, evidence=base, checked_at=iso(NOW))


def plan(status_or_result, state, now=NOW, rules=RULES):
    check = (
        status_or_result
        if isinstance(status_or_result, CheckResult)
        else result(status_or_result)
    )
    return plan_notifications(check, state, now, rules)


def settled(status, since_minutes_ago=600, last_periodic_minutes_ago=5):
    """A state where ``status`` is already the confirmed status."""
    return MonitorState(
        last_status=status.value,
        last_status_since=iso(NOW - timedelta(minutes=since_minutes_ago)),
        last_successful_check_at=iso(NOW - timedelta(minutes=10)),
        last_periodic_notification_at=iso(NOW - timedelta(minutes=last_periodic_minutes_ago)),
        last_build_fingerprint="main.AAA.js",
        open_alert_episode="episode-1" if status is PortalStatus.OPEN else None,
    )


# --- first run --------------------------------------------------------------


def test_first_run_finding_closed_sends_telegram_only():
    actions, _ = plan(PortalStatus.CLOSED, MonitorState())

    assert actions.events == [NotificationEvent.INITIAL_STATUS]
    assert actions.telegram_text is not None
    assert actions.whatsapp_verified_at is None


def test_first_run_finding_open_also_raises_the_critical_alert():
    """An already-open window must not be missed just because we started late."""
    actions, _ = plan(PortalStatus.OPEN, MonitorState())

    assert NotificationEvent.OPENING_ALERT in actions.events
    assert actions.whatsapp_verified_at is not None


def test_first_run_finding_unknown_sends_nothing_yet():
    actions, state = plan(PortalStatus.UNKNOWN, MonitorState())

    assert actions.telegram_text is None
    assert actions.whatsapp_verified_at is None
    assert state.last_status is None


def test_first_run_records_the_status_as_confirmed():
    _, state = plan(PortalStatus.CLOSED, MonitorState())

    assert state.last_status == "CLOSED"
    assert state.last_status_since == iso(NOW)
    assert state.last_successful_check_at == iso(NOW)


# --- steady state -----------------------------------------------------------


def test_closed_again_within_the_interval_sends_nothing():
    actions, _ = plan(PortalStatus.CLOSED, settled(PortalStatus.CLOSED,
                                                   last_periodic_minutes_ago=5))

    assert actions.events == []
    assert actions.telegram_text is None


def test_closed_again_after_the_interval_sends_a_periodic_update():
    actions, _ = plan(PortalStatus.CLOSED, settled(PortalStatus.CLOSED,
                                                   last_periodic_minutes_ago=31))

    assert actions.events == [NotificationEvent.PERIODIC_UPDATE]
    assert actions.whatsapp_verified_at is None


def test_open_again_after_the_interval_sends_telegram_only():
    actions, _ = plan(PortalStatus.OPEN, settled(PortalStatus.OPEN,
                                                 last_periodic_minutes_ago=31))

    assert actions.events == [NotificationEvent.PERIODIC_UPDATE]
    assert actions.whatsapp_verified_at is None


def test_periodic_update_resets_the_interval_clock():
    _, state = plan(PortalStatus.CLOSED, settled(PortalStatus.CLOSED,
                                                 last_periodic_minutes_ago=31))

    assert state.last_periodic_notification_at == iso(NOW)


def test_a_status_that_has_not_changed_keeps_its_original_since_timestamp():
    state_in = settled(PortalStatus.CLOSED, since_minutes_ago=600)
    _, state_out = plan(PortalStatus.CLOSED, state_in)

    assert state_out.last_status_since == state_in.last_status_since


# --- transitions ------------------------------------------------------------


def test_closed_to_open_alerts_on_both_channels_immediately():
    actions, _ = plan(PortalStatus.OPEN, settled(PortalStatus.CLOSED,
                                                 last_periodic_minutes_ago=1))

    assert actions.events == [NotificationEvent.OPENING_ALERT]
    assert actions.telegram_text is not None
    assert actions.whatsapp_verified_at is not None


def test_open_to_closed_alerts_on_telegram_only():
    actions, _ = plan(PortalStatus.CLOSED, settled(PortalStatus.OPEN,
                                                   last_periodic_minutes_ago=1))

    assert actions.events == [NotificationEvent.CLOSING_ALERT]
    assert actions.telegram_text is not None
    assert actions.whatsapp_verified_at is None


def test_opening_records_the_alert_timestamp_and_opens_an_episode():
    _, state = plan(PortalStatus.OPEN, settled(PortalStatus.CLOSED))

    assert state.last_open_alert_at == iso(NOW)
    assert state.open_alert_episode is not None


def test_closing_clears_the_episode_so_a_later_reopen_can_alert_again():
    _, state = plan(PortalStatus.CLOSED, settled(PortalStatus.OPEN))

    assert state.open_alert_episode is None
    assert state.last_close_alert_at == iso(NOW)


def test_reopening_after_a_close_alerts_again():
    closed_after_open = settled(PortalStatus.CLOSED)
    closed_after_open.open_alert_episode = None

    actions, _ = plan(PortalStatus.OPEN, closed_after_open)

    assert actions.whatsapp_verified_at is not None


# --- duplicate suppression --------------------------------------------------


def test_an_open_episode_already_alerted_never_alerts_again():
    """The central guard against duplicate critical alerts."""
    state_in = settled(PortalStatus.OPEN, last_periodic_minutes_ago=31)

    actions, _ = plan(PortalStatus.OPEN, state_in)

    assert NotificationEvent.OPENING_ALERT not in actions.events
    assert actions.whatsapp_verified_at is None


def test_an_unknown_run_between_two_open_runs_does_not_re_alert():
    state_in = settled(PortalStatus.OPEN)
    _, after_unknown = plan(PortalStatus.UNKNOWN, state_in)
    actions, _ = plan(PortalStatus.OPEN, after_unknown)

    assert actions.whatsapp_verified_at is None


# --- critical alert retry ---------------------------------------------------


def test_arming_the_opening_alert_marks_whatsapp_delivery_as_pending():
    _, state = plan(PortalStatus.OPEN, settled(PortalStatus.CLOSED))

    assert state.whatsapp_open_alert_pending is True


def test_a_pending_whatsapp_alert_is_retried_on_the_next_open_run():
    """Telegram already went out; only the WhatsApp leg still needs delivering."""
    state_in = settled(PortalStatus.OPEN, last_periodic_minutes_ago=1)
    state_in.whatsapp_open_alert_pending = True

    actions, _ = plan(PortalStatus.OPEN, state_in)

    assert actions.whatsapp_verified_at is not None
    assert NotificationEvent.OPENING_ALERT not in actions.events


def test_retrying_the_whatsapp_alert_does_not_resend_the_telegram_message():
    state_in = settled(PortalStatus.OPEN, last_periodic_minutes_ago=1)
    state_in.whatsapp_open_alert_pending = True

    actions, _ = plan(PortalStatus.OPEN, state_in)

    assert actions.telegram_text is None


def test_a_delivered_whatsapp_alert_is_not_retried():
    state_in = settled(PortalStatus.OPEN, last_periodic_minutes_ago=1)
    state_in.whatsapp_open_alert_pending = False

    actions, _ = plan(PortalStatus.OPEN, state_in)

    assert actions.whatsapp_verified_at is None


def test_closing_cancels_a_pending_whatsapp_alert():
    """A stale 'it opened' message must not arrive after it closed again."""
    state_in = settled(PortalStatus.OPEN)
    state_in.whatsapp_open_alert_pending = True

    _, state = plan(PortalStatus.CLOSED, state_in)

    assert state.whatsapp_open_alert_pending is False


def test_an_unknown_run_does_not_retry_the_whatsapp_alert():
    state_in = settled(PortalStatus.OPEN)
    state_in.whatsapp_open_alert_pending = True

    actions, _ = plan(PortalStatus.UNKNOWN, state_in)

    assert actions.whatsapp_verified_at is None


# --- UNKNOWN handling -------------------------------------------------------


def test_unknown_never_overwrites_the_confirmed_status():
    _, state = plan(PortalStatus.UNKNOWN, settled(PortalStatus.CLOSED))

    assert state.last_status == "CLOSED"


def test_unknown_never_triggers_an_opening_alert():
    actions, _ = plan(PortalStatus.UNKNOWN, settled(PortalStatus.CLOSED))

    assert actions.whatsapp_verified_at is None
    assert NotificationEvent.OPENING_ALERT not in actions.events


def test_unknown_counts_towards_the_failure_threshold():
    _, state = plan(PortalStatus.UNKNOWN, settled(PortalStatus.CLOSED))

    assert state.consecutive_failures == 1


def test_a_successful_check_resets_the_failure_counter():
    state_in = settled(PortalStatus.CLOSED)
    state_in.consecutive_failures = 2

    _, state = plan(PortalStatus.CLOSED, state_in)

    assert state.consecutive_failures == 0


def test_failures_below_the_threshold_stay_quiet():
    state_in = settled(PortalStatus.CLOSED)
    state_in.consecutive_failures = 1

    actions, _ = plan(PortalStatus.UNKNOWN, state_in)

    assert actions.events == []


def test_reaching_the_failure_threshold_alerts_on_telegram_only():
    state_in = settled(PortalStatus.CLOSED)
    state_in.consecutive_failures = 2

    actions, _ = plan(PortalStatus.UNKNOWN, state_in)

    assert actions.events == [NotificationEvent.FAILURE_ALERT]
    assert actions.whatsapp_verified_at is None


def test_further_failures_within_the_cooldown_do_not_spam():
    state_in = settled(PortalStatus.CLOSED)
    state_in.consecutive_failures = 9
    state_in.last_error_alert_at = iso(NOW - timedelta(minutes=30))

    actions, _ = plan(PortalStatus.UNKNOWN, state_in)

    assert actions.events == []


def test_failures_alert_again_once_the_cooldown_expires():
    state_in = settled(PortalStatus.CLOSED)
    state_in.consecutive_failures = 9
    state_in.last_error_alert_at = iso(NOW - timedelta(minutes=181))

    actions, _ = plan(PortalStatus.UNKNOWN, state_in)

    assert actions.events == [NotificationEvent.FAILURE_ALERT]


def test_recovery_after_a_failure_alert_is_announced():
    state_in = settled(PortalStatus.CLOSED, last_periodic_minutes_ago=1)
    state_in.consecutive_failures = 5
    state_in.last_error_alert_at = iso(NOW - timedelta(minutes=40))

    actions, _ = plan(PortalStatus.CLOSED, state_in)

    assert actions.events == [NotificationEvent.RECOVERY]


# --- front end redeploy heads-up --------------------------------------------


def test_a_changed_build_fingerprint_is_reported_on_telegram():
    state_in = settled(PortalStatus.CLOSED, last_periodic_minutes_ago=1)

    actions, _ = plan(result(PortalStatus.CLOSED, build_fingerprint="main.BBB.js"), state_in)

    assert NotificationEvent.BUILD_CHANGED in actions.events
    assert actions.whatsapp_verified_at is None


def test_the_new_build_fingerprint_is_remembered():
    state_in = settled(PortalStatus.CLOSED)

    _, state = plan(result(PortalStatus.CLOSED, build_fingerprint="main.BBB.js"), state_in)

    assert state.last_build_fingerprint == "main.BBB.js"


def test_the_first_ever_fingerprint_is_recorded_without_an_alert():
    actions, state = plan(PortalStatus.CLOSED, MonitorState())

    assert NotificationEvent.BUILD_CHANGED not in actions.events
    assert state.last_build_fingerprint == "main.AAA.js"


def test_build_change_reporting_can_be_switched_off():
    rules = NotificationRules(
        periodic_interval_minutes=30,
        failure_threshold=3,
        failure_cooldown_minutes=180,
        notify_on_build_change=False,
    )
    state_in = settled(PortalStatus.CLOSED, last_periodic_minutes_ago=1)

    actions, _ = plan(
        result(PortalStatus.CLOSED, build_fingerprint="main.BBB.js"), state_in, rules=rules
    )

    assert actions.events == []


# --- message content --------------------------------------------------------


@pytest.mark.parametrize(
    "status,expected",
    [
        (PortalStatus.CLOSED, "NOT ACCEPTING NEW APPLICATIONS"),
        (PortalStatus.OPEN, "APPLICATIONS OPEN"),
    ],
)
def test_telegram_text_states_the_status_plainly(status, expected):
    actions, _ = plan(status, MonitorState())

    assert expected in actions.telegram_text


def test_opening_telegram_text_links_the_official_portal():
    actions, _ = plan(PortalStatus.OPEN, settled(PortalStatus.CLOSED))

    assert "https://pmsuryaghar.gov.in/" in actions.telegram_text


def test_opening_telegram_text_links_straight_to_the_application_form():
    """The thing to click at 3am is the form, not the marketing homepage."""
    actions, _ = plan(PortalStatus.OPEN, settled(PortalStatus.CLOSED))

    assert "https://consumer.pmsuryaghar.gov.in/consumer/#/login" in actions.telegram_text


def test_opening_telegram_text_leads_with_the_alarm_and_the_verdict():
    actions, _ = plan(PortalStatus.OPEN, settled(PortalStatus.CLOSED))
    first_line = actions.telegram_text.splitlines()[0]

    assert first_line.startswith("\U0001f6a8")
    assert "APPLICATIONS OPEN" in first_line


def test_opening_telegram_text_stays_short_enough_to_read_on_a_lock_screen():
    actions, _ = plan(PortalStatus.OPEN, settled(PortalStatus.CLOSED))

    assert len(actions.telegram_text) < 500, actions.telegram_text


def test_timestamps_are_labelled_ist_not_a_raw_utc_offset():
    actions, _ = plan(PortalStatus.OPEN, settled(PortalStatus.CLOSED))

    assert "23 Dec 2026, 10:00 IST" in actions.telegram_text
    assert actions.whatsapp_verified_at == "23 Dec 2026, 10:00 IST"


def test_opening_telegram_text_still_carries_an_audit_trail():
    actions, _ = plan(PortalStatus.OPEN, settled(PortalStatus.CLOSED))

    assert "main.AAA.js" in actions.telegram_text
