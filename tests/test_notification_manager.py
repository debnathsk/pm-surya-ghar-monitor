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
from src.quiet_hours import QuietHours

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


# --- opening alert repeat count ---------------------------------------------
# The opening alert is the single message this whole system exists to
# deliver. To make sure one dropped notification isn't the only chance you
# get, it can be sent multiple times on Telegram. WhatsApp is deliberately
# excluded: it is billed per message and governed by Meta's template/quality
# policies, so repeating it automatically is not safe.


def test_opening_alert_requests_the_configured_telegram_repeat_count():
    rules = NotificationRules(
        periodic_interval_minutes=30, failure_threshold=3,
        failure_cooldown_minutes=180, notify_on_build_change=True,
        opening_alert_repeat_count=50,
    )

    actions, _ = plan_notifications(result(PortalStatus.OPEN), MonitorState(), NOW, rules)

    assert actions.telegram_repeat == 50


def test_first_run_already_open_also_requests_the_repeat_count():
    rules = NotificationRules(
        periodic_interval_minutes=30, failure_threshold=3,
        failure_cooldown_minutes=180, notify_on_build_change=True,
        opening_alert_repeat_count=50,
    )

    actions, _ = plan_notifications(result(PortalStatus.OPEN), MonitorState(), NOW, rules)

    assert NotificationEvent.OPENING_ALERT in actions.events
    assert actions.telegram_repeat == 50


def test_routine_updates_never_repeat_the_telegram_message():
    rules = NotificationRules(
        periodic_interval_minutes=30, failure_threshold=3,
        failure_cooldown_minutes=180, notify_on_build_change=True,
        opening_alert_repeat_count=50,
    )
    state_in = settled(PortalStatus.CLOSED, last_periodic_minutes_ago=31)

    actions, _ = plan_notifications(result(PortalStatus.CLOSED), state_in, NOW, rules)

    assert actions.telegram_repeat == 1


def test_closing_alert_never_repeats_the_telegram_message():
    rules = NotificationRules(
        periodic_interval_minutes=30, failure_threshold=3,
        failure_cooldown_minutes=180, notify_on_build_change=True,
        opening_alert_repeat_count=50,
    )

    actions, _ = plan_notifications(
        result(PortalStatus.CLOSED), settled(PortalStatus.OPEN, last_periodic_minutes_ago=1),
        NOW, rules,
    )

    assert actions.telegram_repeat == 1


def test_the_whatsapp_opening_alert_is_still_only_sent_once_regardless_of_telegram_repeat():
    rules = NotificationRules(
        periodic_interval_minutes=30, failure_threshold=3,
        failure_cooldown_minutes=180, notify_on_build_change=True,
        opening_alert_repeat_count=50,
    )

    actions, _ = plan_notifications(result(PortalStatus.OPEN), MonitorState(), NOW, rules)

    assert actions.whatsapp_verified_at is not None
    # whatsapp_verified_at being set once is the entire contract for that
    # channel; dispatch() (tested separately) never loops on it.


def test_default_repeat_count_is_one_so_existing_rule_objects_are_unaffected():
    actions, _ = plan(PortalStatus.OPEN, MonitorState())  # RULES has no explicit repeat count

    assert actions.telegram_repeat == 1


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


def test_periodic_status_message_shows_all_three_scheme_counters():
    """The portal's own homepage shows Total Application, Total RTS
    Installations and Household Benefitted side by side; the recurring
    status update should carry all three, matching the portal's own labels."""
    actions, _ = plan(
        result(
            PortalStatus.CLOSED,
            application_count=9531102,
            installation_count=6376568,
            household_count=7484395,
        ),
        MonitorState(),
    )

    assert "Total Application: 9,531,102" in actions.telegram_text
    assert "Total RTS Installations: 6,376,568" in actions.telegram_text
    assert "Household Benefitted: 7,484,395" in actions.telegram_text


ALL_THREE_COUNTERS = dict(
    application_count=9614017,
    installation_count=6403652,
    household_count=7513613,
)
COUNTER_LINES = (
    "Total Application: 9,614,017",
    "Total RTS Installations: 6,403,652",
    "Household Benefitted: 7,513,613",
)


def test_opening_alert_shows_all_three_scheme_counters():
    actions, _ = plan(
        result(PortalStatus.OPEN, **ALL_THREE_COUNTERS), settled(PortalStatus.CLOSED)
    )

    assert NotificationEvent.OPENING_ALERT in actions.events
    for line in COUNTER_LINES:
        assert line in actions.telegram_text


def test_closing_alert_shows_all_three_scheme_counters():
    actions, _ = plan(
        result(PortalStatus.CLOSED, **ALL_THREE_COUNTERS),
        settled(PortalStatus.OPEN, last_periodic_minutes_ago=1),
    )

    assert NotificationEvent.CLOSING_ALERT in actions.events
    for line in COUNTER_LINES:
        assert line in actions.telegram_text


def test_first_run_already_open_alert_shows_all_three_scheme_counters():
    actions, _ = plan(result(PortalStatus.OPEN, **ALL_THREE_COUNTERS), MonitorState())

    for line in COUNTER_LINES:
        assert line in actions.telegram_text


def test_opening_alert_with_counters_still_fits_a_lock_screen_budget():
    actions, _ = plan(
        result(PortalStatus.OPEN, **ALL_THREE_COUNTERS), settled(PortalStatus.CLOSED)
    )

    assert len(actions.telegram_text) < 600, len(actions.telegram_text)


def test_opening_alert_keeps_the_verdict_and_apply_link_ahead_of_the_counters():
    """Counters are context. They must not push the action off the lock screen."""
    actions, _ = plan(
        result(PortalStatus.OPEN, **ALL_THREE_COUNTERS), settled(PortalStatus.CLOSED)
    )
    text = actions.telegram_text

    assert text.index("APPLICATIONS OPEN") < text.index("Total Application")
    assert text.index("consumer.pmsuryaghar.gov.in") < text.index("Total Application")


def test_alerts_omit_a_counter_the_portal_did_not_return_rather_than_printing_none():
    actions, _ = plan(
        result(PortalStatus.OPEN, application_count=9614017, installation_count=None,
               household_count=None),
        settled(PortalStatus.CLOSED),
    )

    assert "Total Application: 9,614,017" in actions.telegram_text
    assert "None" not in actions.telegram_text
    assert "Total RTS Installations" not in actions.telegram_text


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


# --- night mode (quiet hours) ------------------------------------------------
# Between 23:00 and 08:00 IST routine messages are held so repeated updates do
# not wake the user. Held does not mean lost: the planner keeps recording
# facts but does not advance the notification timestamps, so the first run
# after the window sends what was held. Never held: the opening alert (and the
# WhatsApp retry) and the first-run confirmation.

NIGHT_RULES = NotificationRules(
    periodic_interval_minutes=30,
    failure_threshold=3,
    failure_cooldown_minutes=180,
    notify_on_build_change=True,
    opening_alert_repeat_count=50,
    quiet_hours=QuietHours.parse(True, "23:00", "08:00"),
)
NIGHT = datetime(2026, 12, 24, 2, 0, 0, tzinfo=IST)
MORNING = datetime(2026, 12, 24, 8, 0, 0, tzinfo=IST)
LATE_EVENING = datetime(2026, 12, 24, 22, 59, 0, tzinfo=IST)


def settled_at(moment, status, last_periodic_minutes_ago=31):
    """Like settled(), but relative to ``moment`` instead of NOW."""
    return MonitorState(
        last_status=status.value,
        last_status_since=iso(moment - timedelta(minutes=600)),
        last_successful_check_at=iso(moment - timedelta(minutes=10)),
        last_periodic_notification_at=iso(
            moment - timedelta(minutes=last_periodic_minutes_ago)
        ),
        last_build_fingerprint="main.AAA.js",
        open_alert_episode="episode-1" if status is PortalStatus.OPEN else None,
    )


def night_plan(check, state, now=NIGHT, rules=NIGHT_RULES):
    check = check if isinstance(check, CheckResult) else result(check)
    return plan_notifications(check, state, now, rules)


def test_a_due_status_update_is_held_at_night():
    actions, _ = night_plan(PortalStatus.CLOSED, settled_at(NIGHT, PortalStatus.CLOSED))

    assert actions.events == []
    assert actions.telegram_text is None


def test_a_held_status_update_does_not_advance_the_clock_so_it_sends_at_08_00():
    before = settled_at(NIGHT, PortalStatus.CLOSED)
    _, held = night_plan(PortalStatus.CLOSED, before)

    assert held.last_periodic_notification_at == before.last_periodic_notification_at

    actions, _ = night_plan(PortalStatus.CLOSED, held, now=MORNING)

    assert NotificationEvent.PERIODIC_UPDATE in actions.events


def test_an_open_portal_gets_no_routine_reminders_at_night():
    """The 50x burst at the moment it opened is the alert, not a drip of updates."""
    actions, _ = night_plan(PortalStatus.OPEN, settled_at(NIGHT, PortalStatus.OPEN))

    assert actions.events == []
    assert actions.telegram_text is None


def test_the_opening_alert_is_never_held_at_night():
    actions, _ = night_plan(
        PortalStatus.OPEN, settled_at(NIGHT, PortalStatus.CLOSED, last_periodic_minutes_ago=1)
    )

    assert NotificationEvent.OPENING_ALERT in actions.events
    assert actions.telegram_repeat == 50
    assert actions.whatsapp_verified_at is not None


def test_a_first_run_that_finds_the_portal_open_alerts_at_night():
    actions, _ = night_plan(PortalStatus.OPEN, MonitorState())

    assert NotificationEvent.OPENING_ALERT in actions.events
    assert actions.whatsapp_verified_at is not None


def test_a_first_run_at_night_still_confirms_the_monitor_is_running():
    actions, _ = night_plan(PortalStatus.CLOSED, MonitorState())

    assert actions.events == [NotificationEvent.INITIAL_STATUS]
    assert "monitor is now running" in actions.telegram_text


def test_a_pending_whatsapp_retry_is_still_sent_at_night():
    state_in = settled_at(NIGHT, PortalStatus.OPEN, last_periodic_minutes_ago=1)
    state_in.whatsapp_open_alert_pending = True

    actions, _ = night_plan(PortalStatus.OPEN, state_in)

    assert actions.whatsapp_verified_at is not None
    assert actions.telegram_text is None


def test_a_closing_alert_is_held_at_night_but_the_state_still_records_the_close():
    state_in = settled_at(NIGHT, PortalStatus.OPEN, last_periodic_minutes_ago=1)
    state_in.whatsapp_open_alert_pending = True

    actions, state = night_plan(PortalStatus.CLOSED, state_in)

    assert actions.telegram_text is None
    assert actions.events == []
    assert state.last_status == "CLOSED"
    assert state.open_alert_episode is None
    assert state.whatsapp_open_alert_pending is False
    assert state.last_close_alert_at is None


def test_a_portal_that_closes_and_reopens_the_same_night_alerts_again():
    _, closed = night_plan(PortalStatus.CLOSED, settled_at(NIGHT, PortalStatus.OPEN))

    actions, _ = night_plan(
        PortalStatus.OPEN, closed, now=NIGHT + timedelta(minutes=30)
    )

    assert NotificationEvent.OPENING_ALERT in actions.events


def test_a_failure_alert_is_held_at_night_and_sent_at_08_00():
    state_in = settled_at(NIGHT, PortalStatus.CLOSED, last_periodic_minutes_ago=1)
    state_in.consecutive_failures = 2

    actions, held = night_plan(PortalStatus.UNKNOWN, state_in)

    assert actions.events == []
    assert held.last_error_alert_at is None
    assert held.consecutive_failures == 3

    actions, _ = night_plan(PortalStatus.UNKNOWN, held, now=MORNING)

    assert NotificationEvent.FAILURE_ALERT in actions.events


def test_a_recovery_notice_is_held_at_night_and_sent_at_08_00():
    state_in = settled_at(NIGHT, PortalStatus.CLOSED, last_periodic_minutes_ago=1)
    state_in.consecutive_failures = 5
    state_in.last_error_alert_at = iso(NIGHT - timedelta(minutes=40))

    actions, held = night_plan(PortalStatus.CLOSED, state_in)

    assert actions.events == []
    assert held.last_error_alert_at == state_in.last_error_alert_at
    assert held.consecutive_failures == 0

    actions, _ = night_plan(PortalStatus.CLOSED, held, now=MORNING)

    assert NotificationEvent.RECOVERY in actions.events


def test_a_redeploy_notice_is_held_at_night_and_sent_at_08_00():
    state_in = settled_at(NIGHT, PortalStatus.CLOSED, last_periodic_minutes_ago=1)
    redeployed = result(PortalStatus.CLOSED, build_fingerprint="main.BBB.js")

    actions, held = night_plan(redeployed, state_in)

    assert actions.events == []
    assert held.last_build_fingerprint == "main.AAA.js"

    actions, after = night_plan(redeployed, held, now=MORNING)

    assert NotificationEvent.BUILD_CHANGED in actions.events
    assert after.last_build_fingerprint == "main.BBB.js"


def test_a_held_run_still_records_the_successful_check():
    _, state = night_plan(PortalStatus.CLOSED, settled_at(NIGHT, PortalStatus.CLOSED))

    assert state.last_successful_check_at == iso(NIGHT)
    assert state.consecutive_failures == 0


def test_a_disabled_window_holds_nothing():
    actions, _ = night_plan(
        PortalStatus.CLOSED, settled_at(NIGHT, PortalStatus.CLOSED), rules=RULES
    )

    assert NotificationEvent.PERIODIC_UPDATE in actions.events


@pytest.mark.parametrize("moment", [MORNING, LATE_EVENING])
def test_08_00_and_22_59_behave_as_by_day(moment):
    actions, _ = night_plan(
        PortalStatus.CLOSED, settled_at(moment, PortalStatus.CLOSED), now=moment
    )

    assert NotificationEvent.PERIODIC_UPDATE in actions.events


# --- a closing alert held at night is owed, not dropped ----------------------
# Final review finding: a quiet CLOSED transition used to record the close and
# send nothing, and at 08:00 the status no longer differed from the stored one,
# so the real "closed again" message was never sent. It is now carried in
# close_alert_pending and delivered by the first run after the window.


def night_close(state_in=None):
    state_in = state_in or settled_at(NIGHT, PortalStatus.OPEN, last_periodic_minutes_ago=1)
    return night_plan(PortalStatus.CLOSED, state_in)


def test_a_quiet_close_marks_the_closing_alert_as_owed():
    actions, state = night_close()

    assert actions.telegram_text is None
    assert state.close_alert_pending is True


def test_a_closing_alert_held_at_night_is_sent_at_08_00():
    _, owed = night_close()

    actions, _ = night_plan(PortalStatus.CLOSED, owed, now=MORNING)

    assert actions.events == [NotificationEvent.CLOSING_ALERT]
    assert "CLOSED AGAIN" in actions.telegram_text


def test_the_morning_closing_alert_reports_when_the_portal_actually_closed():
    _, owed = night_close()

    actions, _ = night_plan(PortalStatus.CLOSED, owed, now=MORNING)

    assert "Detected at: 24 Dec 2026, 02:00 IST" in actions.telegram_text


def test_the_morning_closing_alert_is_not_delayed_by_the_status_interval():
    """Opened at 07:56 and closed at 07:58: the periodic clock is still fresh."""
    fresh = settled_at(MORNING, PortalStatus.OPEN, last_periodic_minutes_ago=4)
    close_at = datetime(2026, 12, 24, 7, 58, 0, tzinfo=IST)
    _, owed = night_plan(PortalStatus.CLOSED, fresh, now=close_at)

    actions, _ = night_plan(PortalStatus.CLOSED, owed, now=MORNING)

    assert NotificationEvent.CLOSING_ALERT in actions.events


def test_the_morning_closing_alert_replaces_the_status_update_that_run():
    _, owed = night_close()

    actions, state = night_plan(PortalStatus.CLOSED, owed, now=MORNING)

    assert NotificationEvent.PERIODIC_UPDATE not in actions.events
    assert state.close_alert_pending is False
    assert state.last_close_alert_at == iso(MORNING)
    assert state.last_periodic_notification_at == iso(MORNING)


def test_the_owed_closing_alert_is_sent_once_not_on_every_morning_run():
    _, owed = night_close()
    _, sent = night_plan(PortalStatus.CLOSED, owed, now=MORNING)

    actions, _ = night_plan(
        PortalStatus.CLOSED, sent, now=MORNING + timedelta(minutes=10)
    )

    assert NotificationEvent.CLOSING_ALERT not in actions.events


def test_the_owed_closing_alert_waits_through_further_quiet_runs():
    _, owed = night_close()

    actions, still_owed = night_plan(
        PortalStatus.CLOSED, owed, now=NIGHT + timedelta(minutes=10)
    )

    assert actions.events == []
    assert still_owed.close_alert_pending is True


def test_reopening_cancels_the_owed_closing_alert():
    """The 50x opening alert already told the user it is open again."""
    _, owed = night_close()
    reopened_at = NIGHT + timedelta(minutes=30)
    actions, reopened = night_plan(PortalStatus.OPEN, owed, now=reopened_at)

    assert NotificationEvent.OPENING_ALERT in actions.events
    assert reopened.close_alert_pending is False

    morning, _ = night_plan(PortalStatus.OPEN, reopened, now=MORNING)

    assert NotificationEvent.CLOSING_ALERT not in morning.events


def test_an_owed_closing_alert_survives_an_unknown_run_at_08_00():
    _, owed = night_close()

    actions, after = night_plan(PortalStatus.UNKNOWN, owed, now=MORNING)

    assert NotificationEvent.CLOSING_ALERT not in actions.events
    assert after.close_alert_pending is True


def test_a_daytime_close_is_unchanged_and_never_leaves_an_owed_alert():
    day_now = datetime(2026, 12, 24, 14, 0, 0, tzinfo=IST)

    actions, state = night_plan(
        PortalStatus.CLOSED,
        settled_at(day_now, PortalStatus.OPEN, last_periodic_minutes_ago=1),
        now=day_now,
    )

    assert actions.events == [NotificationEvent.CLOSING_ALERT]
    assert state.close_alert_pending is False
