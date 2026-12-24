"""End-to-end tests of one monitoring run.

A fake checker supplies observations, fake channels record what they were
asked to send, and a real LocalFileStateStore provides genuine persistence
across separately constructed Monitor objects - which is how independent
GitHub Actions runs behave.
"""

from datetime import datetime, timedelta, timezone

import pytest

from src.config import Settings
from src.models import HostObservation, Observation, PortalStatus
from src.monitor import Monitor
from src.notification_channel import DeliveryResult
from src.notification_manager import NotificationManager
from src.state_manager import ConcurrentUpdateError, LocalFileStateStore, MonitorState

IST = timezone(timedelta(hours=5, minutes=30))
CLOSURE_BANNER = (
    "Portal is now closed for accepting new Applications. "
    "Once the slots are available, notification will be published."
)

# --- observation builders ---------------------------------------------------


def observation(*, closed=True, broken=False, checked_at="2026-12-23T10:00:00+05:30"):
    if broken:
        return Observation(
            checked_at=checked_at,
            home=HostObservation(reachable=False, error="net::ERR_CONNECTION_TIMED_OUT"),
            consumer=HostObservation(reachable=False, error="net::ERR_CONNECTION_TIMED_OUT"),
        )
    banner = [CLOSURE_BANNER] if closed else []
    return Observation(
        checked_at=checked_at,
        home=HostObservation(
            reachable=True,
            marquee_texts=banner,
            menu_items=["Consumer", "Vendor", "Discom"],
            announcements=["Call for proposal (CfP) for DERMS projects."] + banner,
            dashboard={"applicationCount": 9531102, "houseHoldNumber": 7484395},
            build_fingerprint="main.AAA.js",
        ),
        consumer=HostObservation(
            reachable=True,
            marquee_texts=banner,
            form_markers={
                "apply_heading": True,
                "mobile_input": True,
                "captcha_image": True,
                "verify_button": True,
            },
        ),
    )


# --- fakes ------------------------------------------------------------------


class FakeChecker:
    """Serves queued observations; repeats the last one once exhausted."""

    def __init__(self, *observations):
        self.queue = list(observations)
        self.call_count = 0

    def observe(self):
        self.call_count += 1
        if len(self.queue) > 1:
            return self.queue.pop(0)
        return self.queue[0]


class FakeTelegram:
    def __init__(self, result=None):
        self.sent = []
        self._result = result or DeliveryResult(ok=True, attempts=1)

    def send(self, text):
        self.sent.append(text)
        return self._result


class FakeWhatsApp:
    def __init__(self, result=None, raises=None):
        self.sent = []
        self._result = result or DeliveryResult(ok=True, attempts=1)
        self._raises = raises

    def send_opening_alert(self, verified_at):
        self.sent.append(verified_at)
        if self._raises:
            raise self._raises
        return self._result


# --- harness ----------------------------------------------------------------


@pytest.fixture
def settings():
    s = Settings.load()
    s.monitoring.reverify_open = False
    s.monitoring.reverify_delay_seconds = 0
    return s


def build_monitor(settings, store, checker, telegram=None, whatsapp=None, now=None):
    telegram = telegram if telegram is not None else FakeTelegram()
    whatsapp = whatsapp if whatsapp is not None else FakeWhatsApp()
    return Monitor(
        settings=settings,
        checker=checker,
        # sleeper=lambda _s: None here is NotificationManager's own repeat
        # pacing delay, not Monitor's. The shipped config repeats the
        # opening alert 50 times; without this, these tests would really
        # sleep ~49 seconds per opening-alert scenario.
        notifications=NotificationManager(telegram, whatsapp, sleeper=lambda _s: None),
        store=store,
        clock=lambda: now or datetime(2026, 12, 23, 10, 0, tzinfo=IST),
        sleeper=lambda _s: None,
    ), telegram, whatsapp


# --- 1-2. closed, then closed again -----------------------------------------


def test_first_run_on_a_closed_portal_messages_telegram_only(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    monitor, telegram, whatsapp = build_monitor(settings, store, FakeChecker(observation()))

    report = monitor.run_once()

    assert report.status is PortalStatus.CLOSED
    assert len(telegram.sent) == 1
    assert whatsapp.sent == []


def test_a_second_closed_run_inside_the_interval_stays_silent(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    first, _, _ = build_monitor(settings, store, FakeChecker(observation()))
    first.run_once()

    second, telegram, whatsapp = build_monitor(
        settings, store, FakeChecker(observation()),
        now=datetime(2026, 12, 23, 10, 5, tzinfo=IST),
    )
    second.run_once()

    assert telegram.sent == []
    assert whatsapp.sent == []


def test_a_closed_run_after_the_interval_sends_a_periodic_update(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation()))[0].run_once()

    later, telegram, _ = build_monitor(
        settings, store, FakeChecker(observation()),
        now=datetime(2026, 12, 23, 10, 35, tzinfo=IST),
    )
    later.run_once()

    assert len(telegram.sent) == 1
    assert "NOT ACCEPTING NEW APPLICATIONS" in telegram.sent[0]


# --- 3-5. transitions --------------------------------------------------------


def test_closed_to_open_alerts_on_both_channels(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=True)))[0].run_once()

    opening, telegram, whatsapp = build_monitor(
        settings, store, FakeChecker(observation(closed=False)),
        now=datetime(2026, 12, 23, 10, 10, tzinfo=IST),
    )
    report = opening.run_once()

    assert report.status is PortalStatus.OPEN
    # The opening alert repeats on Telegram per settings.telegram's shipped
    # config (default 50) for redundancy; WhatsApp still fires exactly once.
    assert len(telegram.sent) == settings.telegram.opening_alert_repeat_count
    assert all("APPLICATIONS OPEN" in msg for msg in telegram.sent)
    assert len(whatsapp.sent) == 1


def test_open_remaining_open_does_not_re_alert_whatsapp(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=False)))[0].run_once()

    again, _, whatsapp = build_monitor(
        settings, store, FakeChecker(observation(closed=False)),
        now=datetime(2026, 12, 23, 10, 40, tzinfo=IST),
    )
    again.run_once()

    assert whatsapp.sent == []


def test_open_to_closed_alerts_on_telegram_only(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=False)))[0].run_once()

    closing, telegram, whatsapp = build_monitor(
        settings, store, FakeChecker(observation(closed=True)),
        now=datetime(2026, 12, 23, 10, 10, tzinfo=IST),
    )
    closing.run_once()

    assert "CLOSED AGAIN" in telegram.sent[0]
    assert whatsapp.sent == []


# --- 6-8. unknown and failures ----------------------------------------------


def test_an_unreachable_site_never_produces_a_status_alert(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    monitor, telegram, whatsapp = build_monitor(
        settings, store, FakeChecker(observation(broken=True))
    )

    report = monitor.run_once()

    assert report.status is PortalStatus.UNKNOWN
    assert telegram.sent == []
    assert whatsapp.sent == []


def test_unknown_does_not_overwrite_the_last_confirmed_status(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=True)))[0].run_once()

    build_monitor(
        settings, store, FakeChecker(observation(broken=True)),
        now=datetime(2026, 12, 23, 10, 10, tzinfo=IST),
    )[0].run_once()

    stored, _ = store.read()
    assert stored.last_status == "CLOSED"


def test_repeated_failures_raise_a_telegram_failure_alert(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=True)))[0].run_once()

    telegram = None
    for minute in (10, 20, 30):
        monitor, telegram, whatsapp = build_monitor(
            settings, store, FakeChecker(observation(broken=True)),
            now=datetime(2026, 12, 23, 10, minute, tzinfo=IST),
        )
        monitor.run_once()

    assert len(telegram.sent) == 1
    assert "CHECKS FAILING" in telegram.sent[0]
    assert whatsapp.sent == []


# --- 9-10. delivery failures -------------------------------------------------


def test_a_telegram_outage_does_not_crash_the_run(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    monitor, _, _ = build_monitor(
        settings, store, FakeChecker(observation()),
        telegram=FakeTelegram(DeliveryResult(ok=False, detail="HTTP 503")),
    )

    report = monitor.run_once()

    assert report.status is PortalStatus.CLOSED
    assert report.delivery_failed is True


def test_a_whatsapp_outage_still_delivers_the_telegram_alert(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=True)))[0].run_once()

    opening, telegram, whatsapp = build_monitor(
        settings, store, FakeChecker(observation(closed=False)),
        whatsapp=FakeWhatsApp(DeliveryResult(ok=False, detail="HTTP 500")),
        now=datetime(2026, 12, 23, 10, 10, tzinfo=IST),
    )
    opening.run_once()

    assert len(telegram.sent) == settings.telegram.opening_alert_repeat_count
    assert len(whatsapp.sent) == 1


def test_a_whatsapp_exception_cannot_escape_the_run(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=True)))[0].run_once()

    opening, telegram, _ = build_monitor(
        settings, store, FakeChecker(observation(closed=False)),
        whatsapp=FakeWhatsApp(raises=RuntimeError("boom")),
        now=datetime(2026, 12, 23, 10, 10, tzinfo=IST),
    )
    report = opening.run_once()

    assert report.status is PortalStatus.OPEN
    assert len(telegram.sent) == settings.telegram.opening_alert_repeat_count


def test_a_failed_critical_alert_is_retried_on_the_next_run(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=True)))[0].run_once()
    build_monitor(
        settings, store, FakeChecker(observation(closed=False)),
        whatsapp=FakeWhatsApp(DeliveryResult(ok=False, detail="HTTP 500")),
        now=datetime(2026, 12, 23, 10, 2, tzinfo=IST),
    )[0].run_once()

    retry, telegram, whatsapp = build_monitor(
        settings, store, FakeChecker(observation(closed=False)),
        now=datetime(2026, 12, 23, 10, 4, tzinfo=IST),
    )
    retry.run_once()

    assert len(whatsapp.sent) == 1
    assert telegram.sent == []


def test_a_delivered_critical_alert_is_not_retried(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=True)))[0].run_once()
    build_monitor(
        settings, store, FakeChecker(observation(closed=False)),
        now=datetime(2026, 12, 23, 10, 10, tzinfo=IST),
    )[0].run_once()

    later, _, whatsapp = build_monitor(
        settings, store, FakeChecker(observation(closed=False)),
        now=datetime(2026, 12, 23, 10, 20, tzinfo=IST),
    )
    later.run_once()

    assert whatsapp.sent == []


# --- 11-12. persistence ------------------------------------------------------


def test_state_written_by_one_run_is_read_by_the_next(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation()))[0].run_once()

    stored, _ = LocalFileStateStore(tmp_path / "state.json").read()

    assert stored.last_status == "CLOSED"
    assert stored.last_successful_check_at == "2026-12-23T10:00:00+05:30"
    assert stored.last_build_fingerprint == "main.AAA.js"


def test_a_quiet_run_still_records_the_successful_check(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation()))[0].run_once()

    quiet, telegram, _ = build_monitor(
        settings, store, FakeChecker(observation()),
        now=datetime(2026, 12, 23, 10, 5, tzinfo=IST),
    )
    quiet.run_once()

    stored, _ = store.read()
    assert telegram.sent == []
    assert stored.last_successful_check_at == "2026-12-23T10:05:00+05:30"


# --- 13. concurrency ---------------------------------------------------------


class ConflictingStore:
    """A store whose claiming write always loses the race."""

    def __init__(self, state):
        self._state = state

    def read(self):
        return MonitorState.from_dict(self._state.to_dict()), "stale-revision"

    def write(self, state, revision):
        raise ConcurrentUpdateError("another run got there first")


def test_losing_the_state_race_suppresses_this_runs_notifications(settings):
    """Two overlapping runs must not both send the opening alert."""
    store = ConflictingStore(MonitorState(last_status="CLOSED",
                                          last_status_since="2026-12-23T09:00:00+05:30"))
    monitor, telegram, whatsapp = build_monitor(
        settings, store, FakeChecker(observation(closed=False)),
        now=datetime(2026, 12, 23, 10, 10, tzinfo=IST),
    )

    report = monitor.run_once()

    assert telegram.sent == []
    assert whatsapp.sent == []
    assert "concurrent" in (report.aborted_reason or "").lower()


# --- 14. OPEN re-verification -------------------------------------------------


def test_a_candidate_opening_is_confirmed_by_a_second_check(settings, tmp_path):
    settings.monitoring.reverify_open = True
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=True)))[0].run_once()

    checker = FakeChecker(observation(closed=False), observation(closed=False))
    opening, telegram, whatsapp = build_monitor(
        settings, store, checker, now=datetime(2026, 12, 23, 10, 10, tzinfo=IST),
    )
    opening.run_once()

    assert checker.call_count == 2
    assert len(whatsapp.sent) == 1


def test_an_opening_that_fails_re_verification_is_downgraded_to_unknown(settings, tmp_path):
    settings.monitoring.reverify_open = True
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=True)))[0].run_once()

    checker = FakeChecker(observation(closed=False), observation(broken=True))
    opening, telegram, whatsapp = build_monitor(
        settings, store, checker, now=datetime(2026, 12, 23, 10, 10, tzinfo=IST),
    )
    report = opening.run_once()

    assert report.status is PortalStatus.UNKNOWN
    assert whatsapp.sent == []
    assert telegram.sent == []


def test_re_verification_is_skipped_when_the_portal_was_already_open(settings, tmp_path):
    """No point paying for a second page load to confirm what we already know."""
    settings.monitoring.reverify_open = True
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=False)))[0].run_once()

    checker = FakeChecker(observation(closed=False))
    later, _, _ = build_monitor(
        settings, store, checker, now=datetime(2026, 12, 23, 10, 40, tzinfo=IST),
    )
    later.run_once()

    assert checker.call_count == 1


# --- night mode ---------------------------------------------------------------
# Run through the real Monitor with the shipped config (night mode 23:00 to
# 08:00 IST) and a persistent store, the way separate scheduled runs behave.


def day(hour, minute, day_of_month=23):
    return datetime(2026, 12, day_of_month, hour, minute, tzinfo=IST)


def test_a_routine_status_run_at_night_sends_nothing(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation()), now=day(22, 0))[0].run_once()

    night, telegram, whatsapp = build_monitor(
        settings, store, FakeChecker(observation()), now=day(2, 0, 24)
    )
    night.run_once()

    assert telegram.sent == []
    assert whatsapp.sent == []


def test_an_opening_at_night_still_alerts_fifty_times_and_once_on_whatsapp(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=True)), now=day(22, 0))[0].run_once()

    opening, telegram, whatsapp = build_monitor(
        settings, store, FakeChecker(observation(closed=False)), now=day(2, 0, 24)
    )
    report = opening.run_once()

    assert report.status is PortalStatus.OPEN
    assert len(telegram.sent) == settings.telegram.opening_alert_repeat_count
    assert len(whatsapp.sent) == 1


def test_the_status_held_overnight_goes_out_on_the_first_run_after_08_00(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation()), now=day(22, 0))[0].run_once()

    late, telegram_late, _ = build_monitor(
        settings, store, FakeChecker(observation()), now=day(7, 50, 24)
    )
    late.run_once()
    morning, telegram_morning, _ = build_monitor(
        settings, store, FakeChecker(observation()), now=day(8, 0, 24)
    )
    morning.run_once()

    assert telegram_late.sent == []
    assert len(telegram_morning.sent) == 1
    assert "NOT ACCEPTING NEW APPLICATIONS" in telegram_morning.sent[0]


def test_the_very_first_run_at_night_confirms_the_monitor_is_running(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")

    monitor, telegram, whatsapp = build_monitor(
        settings, store, FakeChecker(observation()), now=day(2, 0, 24)
    )
    monitor.run_once()

    assert len(telegram.sent) == 1
    assert "monitor is now running" in telegram.sent[0]
    assert whatsapp.sent == []


def test_night_mode_can_be_switched_off_in_config(settings, tmp_path):
    settings.telegram.quiet_hours_enabled = False
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation()), now=day(1, 0, 24))[0].run_once()

    later, telegram, _ = build_monitor(
        settings, store, FakeChecker(observation()), now=day(1, 35, 24)
    )
    later.run_once()

    assert len(telegram.sent) == 1


def test_a_close_held_overnight_is_announced_on_the_first_run_after_08_00(settings, tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")
    build_monitor(settings, store, FakeChecker(observation(closed=False)), now=day(22, 0))[0].run_once()

    closing, telegram_night, _ = build_monitor(
        settings, store, FakeChecker(observation(closed=True)), now=day(3, 0, 24)
    )
    closing.run_once()
    morning, telegram_morning, _ = build_monitor(
        settings, store, FakeChecker(observation(closed=True)), now=day(8, 0, 24)
    )
    morning.run_once()

    assert telegram_night.sent == []
    assert len(telegram_morning.sent) == 1
    assert "CLOSED AGAIN" in telegram_morning.sent[0]
