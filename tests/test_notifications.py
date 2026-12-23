"""Tests for the Telegram and WhatsApp delivery channels.

No real message is ever sent: every test injects a fake HTTP session and a
fake sleeper, so retries and backoff are exercised without wall-clock delay.
"""

import json

from src.telegram_notifier import TelegramNotifier
from src.whatsapp_notifier import WhatsAppNotifier

# --- fakes ------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = json.dumps(self._payload)

    def json(self):
        return self._payload


class FakeHTTP:
    """Returns queued responses in order; raises the queued exceptions."""

    def __init__(self, *responses):
        self.queue = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, "kwargs": kwargs})
        item = self.queue.pop(0) if self.queue else FakeResponse(200, {"ok": True})
        if isinstance(item, Exception):
            raise item
        return item


class FakeSleeper:
    def __init__(self):
        self.delays = []

    def __call__(self, seconds):
        self.delays.append(seconds)


def telegram(http, sleeper=None, **kwargs):
    return TelegramNotifier(
        bot_token="123456:SECRET-TOKEN",
        chat_id="99887766",
        session=http,
        sleeper=sleeper or FakeSleeper(),
        max_attempts=kwargs.pop("max_attempts", 3),
        **kwargs,
    )


def whatsapp(http, sleeper=None, **kwargs):
    return WhatsAppNotifier(
        access_token="EAA-SECRET-TOKEN",
        phone_number_id="555000111",
        recipient_number="919812345678",
        template_name="pmsg_applications_open",
        template_language="en",
        session=http,
        sleeper=sleeper or FakeSleeper(),
        max_attempts=kwargs.pop("max_attempts", 3),
        **kwargs,
    )


# --- Telegram ---------------------------------------------------------------


def test_telegram_posts_the_message_to_the_configured_chat():
    http = FakeHTTP(FakeResponse(200, {"ok": True}))

    result = telegram(http).send("hello")

    assert result.ok is True
    assert http.calls[0]["url"].endswith("/bot123456:SECRET-TOKEN/sendMessage")
    assert http.calls[0]["kwargs"]["json"]["chat_id"] == "99887766"
    assert http.calls[0]["kwargs"]["json"]["text"] == "hello"


def test_telegram_failure_detail_does_not_leak_the_bot_token():
    http = FakeHTTP(FakeResponse(401, {"description": "Unauthorized"}))

    result = telegram(http).send("hello")

    assert result.ok is False
    assert "SECRET-TOKEN" not in result.detail


def test_telegram_retries_a_server_error_then_succeeds():
    http = FakeHTTP(FakeResponse(500, {}), FakeResponse(200, {"ok": True}))

    result = telegram(http).send("hello")

    assert result.ok is True
    assert len(http.calls) == 2


def test_telegram_backs_off_exponentially_between_retries():
    sleeper = FakeSleeper()
    http = FakeHTTP(FakeResponse(500, {}), FakeResponse(500, {}), FakeResponse(200, {"ok": True}))

    telegram(http, sleeper=sleeper).send("hello")

    assert sleeper.delays == [2, 4]


def test_telegram_honours_the_retry_after_hint_on_rate_limit():
    sleeper = FakeSleeper()
    http = FakeHTTP(
        FakeResponse(429, {"parameters": {"retry_after": 17}}),
        FakeResponse(200, {"ok": True}),
    )

    telegram(http, sleeper=sleeper).send("hello")

    assert sleeper.delays == [17]


def test_telegram_gives_up_after_the_attempt_limit():
    http = FakeHTTP(FakeResponse(503, {}), FakeResponse(503, {}), FakeResponse(503, {}))

    result = telegram(http).send("hello")

    assert result.ok is False
    assert len(http.calls) == 3


def test_telegram_does_not_retry_invalid_credentials():
    """A bad token will not fix itself; burning retries only delays the run."""
    http = FakeHTTP(FakeResponse(401, {"description": "Unauthorized"}))

    result = telegram(http).send("hello")

    assert result.ok is False
    assert len(http.calls) == 1


def test_telegram_survives_a_network_exception():
    http = FakeHTTP(ConnectionError("dns failure"), ConnectionError("dns failure"),
                    ConnectionError("dns failure"))

    result = telegram(http).send("hello")

    assert result.ok is False
    assert "dns failure" in result.detail


def test_telegram_reports_not_configured_when_credentials_are_absent():
    notifier = TelegramNotifier(bot_token="", chat_id="", session=FakeHTTP())

    result = notifier.send("hello")

    assert result.ok is False
    assert result.skipped is True


# --- WhatsApp ---------------------------------------------------------------


def test_whatsapp_sends_an_approved_template_to_the_recipient():
    http = FakeHTTP(FakeResponse(200, {"messages": [{"id": "wamid.X"}]}))

    result = whatsapp(http).send_opening_alert("23 Dec 2026, 10:05 IST")

    assert result.ok is True
    body = http.calls[0]["kwargs"]["json"]
    assert body["to"] == "919812345678"
    assert body["type"] == "template"
    assert body["template"]["name"] == "pmsg_applications_open"
    assert body["template"]["language"]["code"] == "en"


def test_whatsapp_passes_the_verification_timestamp_as_the_template_parameter():
    http = FakeHTTP(FakeResponse(200, {"messages": [{"id": "wamid.X"}]}))

    whatsapp(http).send_opening_alert("23 Dec 2026, 10:05 IST")

    params = http.calls[0]["kwargs"]["json"]["template"]["components"][0]["parameters"]
    assert params[0]["text"] == "23 Dec 2026, 10:05 IST"


def test_whatsapp_posts_to_the_configured_phone_number_id():
    http = FakeHTTP(FakeResponse(200, {"messages": [{"id": "wamid.X"}]}))

    whatsapp(http).send_opening_alert("now")

    assert "/555000111/messages" in http.calls[0]["url"]


def test_whatsapp_uses_a_bearer_header_not_a_url_parameter():
    http = FakeHTTP(FakeResponse(200, {"messages": [{"id": "wamid.X"}]}))

    whatsapp(http).send_opening_alert("now")

    assert "EAA-SECRET-TOKEN" not in http.calls[0]["url"]
    assert http.calls[0]["kwargs"]["headers"]["Authorization"] == "Bearer EAA-SECRET-TOKEN"


def test_whatsapp_falls_back_to_plain_text_when_the_template_is_rejected():
    """If the template is not approved yet, still try the 24-hour session path."""
    http = FakeHTTP(
        FakeResponse(400, {"error": {"code": 132001, "message": "Template name does not exist"}}),
        FakeResponse(200, {"messages": [{"id": "wamid.Y"}]}),
    )

    result = whatsapp(http, allow_plain_text_fallback=True).send_opening_alert("now")

    assert result.ok is True
    assert http.calls[1]["kwargs"]["json"]["type"] == "text"


def test_whatsapp_fallback_is_off_unless_enabled():
    http = FakeHTTP(
        FakeResponse(400, {"error": {"code": 132001, "message": "Template name does not exist"}}),
    )

    result = whatsapp(http, allow_plain_text_fallback=False).send_opening_alert("now")

    assert result.ok is False
    assert len(http.calls) == 1


def test_whatsapp_failure_detail_does_not_leak_the_access_token():
    http = FakeHTTP(FakeResponse(401, {"error": {"message": "Invalid OAuth token"}}))

    result = whatsapp(http).send_opening_alert("now")

    assert result.ok is False
    assert "EAA-SECRET-TOKEN" not in result.detail


def test_whatsapp_retries_a_server_error_then_succeeds():
    http = FakeHTTP(FakeResponse(500, {}), FakeResponse(200, {"messages": [{"id": "w"}]}))

    result = whatsapp(http).send_opening_alert("now")

    assert result.ok is True
    assert len(http.calls) == 2


def test_whatsapp_survives_a_network_exception():
    http = FakeHTTP(TimeoutError("read timeout"), TimeoutError("read timeout"),
                    TimeoutError("read timeout"))

    result = whatsapp(http).send_opening_alert("now")

    assert result.ok is False
    assert "read timeout" in result.detail


def test_whatsapp_reports_not_configured_when_credentials_are_absent():
    notifier = WhatsAppNotifier(
        access_token="", phone_number_id="", recipient_number="", session=FakeHTTP()
    )

    result = notifier.send_opening_alert("now")

    assert result.skipped is True
    assert result.ok is False
