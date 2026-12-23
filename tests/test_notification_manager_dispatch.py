"""Tests for NotificationManager.dispatch's critical-alert repeat behavior.

The opening alert is the single most important message this monitor sends.
To avoid one dropped notification, a phone on silent, or a glance that comes
a second too late being the only chance to see it, it is sent multiple times
on Telegram - configurable, defaults to 50 in the shipped config.

WhatsApp stays at exactly one message, deliberately. It is billed per
message and governed by Meta's template/quality policies: sending the same
template dozens of times in a burst risks the number being rate-limited or
flagged, and costs money for no real benefit once the first message lands.
"""

from src.notification_channel import DeliveryResult
from src.notification_manager import NotificationManager, PlannedNotifications


class FakeTelegram:
    """Returns queued results in order; repeats the last one once exhausted."""

    def __init__(self, results=None):
        self.sent: list[str] = []
        self._results = list(results) if results is not None else None

    def send(self, text):
        self.sent.append(text)
        if self._results is None:
            return DeliveryResult(ok=True, attempts=1)
        idx = min(len(self.sent) - 1, len(self._results) - 1)
        return self._results[idx]


class FakeWhatsApp:
    def __init__(self):
        self.sent: list[str] = []

    def send_opening_alert(self, verified_at):
        self.sent.append(verified_at)
        return DeliveryResult(ok=True, attempts=1)


class FakeSleeper:
    def __init__(self):
        self.delays: list[float] = []

    def __call__(self, seconds):
        self.delays.append(seconds)


def manager(telegram=None, whatsapp=None, sleeper=None, repeat_delay=1.0, **kwargs):
    return NotificationManager(
        telegram if telegram is not None else FakeTelegram(),
        whatsapp if whatsapp is not None else FakeWhatsApp(),
        repeat_delay_seconds=repeat_delay,
        sleeper=sleeper if sleeper is not None else FakeSleeper(),
        **kwargs,
    )


def test_a_routine_update_sends_telegram_exactly_once():
    telegram = FakeTelegram()

    manager(telegram=telegram).dispatch(PlannedNotifications(telegram_text="status update"))

    assert telegram.sent == ["status update"]


def test_an_opening_alert_sends_telegram_the_configured_number_of_times():
    telegram = FakeTelegram()

    manager(telegram=telegram).dispatch(
        PlannedNotifications(telegram_text="OPEN!", telegram_repeat=50)
    )

    assert telegram.sent == ["OPEN!"] * 50


def test_whatsapp_is_still_sent_exactly_once_even_when_telegram_repeats():
    whatsapp = FakeWhatsApp()

    manager(whatsapp=whatsapp).dispatch(
        PlannedNotifications(telegram_text="OPEN!", telegram_repeat=50, whatsapp_verified_at="now")
    )

    assert whatsapp.sent == ["now"]


def test_repeated_sends_are_paced_between_messages_not_after_the_last_one():
    sleeper = FakeSleeper()

    manager(sleeper=sleeper, repeat_delay=2.0).dispatch(
        PlannedNotifications(telegram_text="OPEN!", telegram_repeat=5)
    )

    assert sleeper.delays == [2.0, 2.0, 2.0, 2.0]


def test_a_single_send_never_invokes_the_pacing_sleeper():
    sleeper = FakeSleeper()

    manager(sleeper=sleeper).dispatch(PlannedNotifications(telegram_text="status update"))

    assert sleeper.delays == []


def test_the_aggregated_result_is_ok_when_every_repeat_succeeds():
    report = manager().dispatch(PlannedNotifications(telegram_text="OPEN!", telegram_repeat=3))

    assert report.telegram.ok is True
    assert report.telegram.attempts == 3


def test_the_aggregated_result_is_still_ok_when_only_one_repeat_gets_through():
    """The point of repeating is redundancy: one success means you were
    actually notified, so the aggregate must not read as a failure."""
    telegram = FakeTelegram(results=[
        DeliveryResult(ok=False, detail="HTTP 500", attempts=3),
        DeliveryResult(ok=True, attempts=1),
        DeliveryResult(ok=False, detail="HTTP 500", attempts=3),
    ])

    report = manager(telegram=telegram).dispatch(
        PlannedNotifications(telegram_text="OPEN!", telegram_repeat=3)
    )

    assert report.telegram.ok is True
    assert "1/3" in report.telegram.detail


def test_the_aggregated_result_reports_failure_only_when_every_repeat_fails():
    telegram = FakeTelegram(results=[DeliveryResult(ok=False, detail="HTTP 500", attempts=3)])

    report = manager(telegram=telegram).dispatch(
        PlannedNotifications(telegram_text="OPEN!", telegram_repeat=3)
    )

    assert report.telegram.ok is False
    assert "0/3" in report.telegram.detail
    assert "HTTP 500" in report.telegram.detail


def test_a_disabled_telegram_channel_skips_without_attempting_any_repeats():
    telegram = FakeTelegram()

    report = manager(telegram=telegram, telegram_enabled=False).dispatch(
        PlannedNotifications(telegram_text="OPEN!", telegram_repeat=50)
    )

    assert telegram.sent == []
    assert report.telegram.skipped is True


def test_repeat_of_one_returns_the_single_send_result_unmodified():
    """Exact pass-through for the common case, so routine messages keep
    their original detail text instead of an aggregated summary."""
    telegram = FakeTelegram(results=[DeliveryResult(ok=False, detail="HTTP 503", attempts=2)])

    report = manager(telegram=telegram).dispatch(
        PlannedNotifications(telegram_text="status update", telegram_repeat=1)
    )

    assert report.telegram.detail == "HTTP 503"
    assert report.telegram.attempts == 2
