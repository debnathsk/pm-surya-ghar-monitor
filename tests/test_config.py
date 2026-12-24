"""Tests for configuration loading and credential handling.

The hard requirement these protect: behaviour comes from YAML, credentials
come only from the environment, and no credential ever reaches a log line.
"""

import logging

import pytest

from src.config import Credentials, Settings
from src.quiet_hours import QuietHours
from src.logger import RedactingFilter


def test_the_shipped_config_file_loads():
    settings = Settings.load()

    assert settings.monitoring.home_url.startswith("https://pmsuryaghar.gov.in")
    assert settings.telegram.periodic_interval_minutes == 10


def test_the_shipped_config_repeats_the_opening_alert_fifty_times():
    settings = Settings.load()

    assert settings.telegram.opening_alert_repeat_count == 50


def test_the_shipped_config_enables_night_mode_from_23_00_to_08_00():
    settings = Settings.load()

    assert settings.telegram.quiet_hours_enabled is True
    # Strings, not ints: proves the YAML values are quoted ("23:00" unquoted
    # would load as the integer 1380).
    assert settings.telegram.quiet_hours_start == "23:00"
    assert settings.telegram.quiet_hours_end == "08:00"


def test_the_quiet_window_defaults_when_the_config_omits_it():
    window = Settings.from_dict({}).telegram.quiet_window()

    assert window == QuietHours.parse(True, "23:00", "08:00")


def test_the_quiet_window_can_be_switched_off_in_config():
    settings = Settings.from_dict(
        {"notifications": {"telegram": {"quiet_hours_enabled": False}}}
    )

    assert settings.telegram.quiet_window().enabled is False


def test_a_malformed_quiet_time_fails_at_load():
    with pytest.raises(ValueError, match="'8am'"):
        Settings.from_dict({"notifications": {"telegram": {"quiet_hours_start": "8am"}}})


def test_an_unquoted_yaml_time_fails_at_load_instead_of_disabling_night_mode():
    """PyYAML reads an unquoted 23:00 as the integer 1380."""
    with pytest.raises(ValueError, match="1380"):
        Settings.from_dict({"notifications": {"telegram": {"quiet_hours_start": 1380}}})


def test_the_shipped_config_restricts_whatsapp_to_the_opening_event():
    settings = Settings.load()

    assert settings.whatsapp.notify_on == ["closed_to_open"]


def test_missing_sections_fall_back_to_defaults():
    settings = Settings.from_dict({})

    assert settings.monitoring.failure_threshold == 3
    assert settings.state.backend == "github"


def test_unknown_config_keys_are_ignored():
    settings = Settings.from_dict({"monitoring": {"failure_threshold": 7, "nonsense": True}})

    assert settings.monitoring.failure_threshold == 7


def test_urls_are_read_from_the_nested_urls_block():
    settings = Settings.from_dict(
        {"monitoring": {"urls": {"home": "https://example.test/", "consumer_login": "https://c.test/"}}}
    )

    assert settings.monitoring.home_url == "https://example.test/"
    assert settings.monitoring.consumer_login_url == "https://c.test/"


def test_a_folded_yaml_user_agent_is_collapsed_to_one_line():
    settings = Settings.from_dict({"monitoring": {"user_agent": "Mozilla/5.0\n  (X11)\n"}})

    assert settings.monitoring.user_agent == "Mozilla/5.0 (X11)"


def test_credentials_come_from_the_environment():
    creds = Credentials.from_env({
        "TELEGRAM_BOT_TOKEN": " 123:ABC ",
        "TELEGRAM_CHAT_ID": "4242",
        "GITHUB_REPOSITORY": "me/pm-surya-ghar-monitor",
    })

    assert creds.telegram_bot_token == "123:ABC"
    assert creds.telegram_chat_id == "4242"
    assert creds.github_repository == "me/pm-surya-ghar-monitor"


def test_an_explicit_state_token_overrides_the_workflow_token():
    creds = Credentials.from_env({
        "GITHUB_TOKEN": "builtin", "GITHUB_STATE_TOKEN": "explicit",
    })

    assert creds.github_token == "explicit"


def test_absent_credentials_are_empty_rather_than_missing():
    creds = Credentials.from_env({})

    assert creds.telegram_bot_token == ""
    assert creds.secret_values() == ()


def test_no_credential_is_read_from_the_yaml_file():
    raw = Settings.load.__doc__  # sanity: loader has no credential parameters
    settings = Settings.from_dict({
        "notifications": {"telegram": {"bot_token": "leaked-into-yaml"}}
    })

    assert not hasattr(settings.telegram, "bot_token")
    assert raw is None or "token" not in str(raw).lower()


def test_logs_go_to_stderr_so_stdout_stays_pure_json():
    """The workflow tees stdout into run-report.json and parses it.

    Interleaving log lines with the report made that artifact invalid JSON.
    """
    import sys

    from src.logger import configure

    logger = configure("INFO", ())

    streams = [h.stream for h in logger.handlers if hasattr(h, "stream")]
    assert streams, "configure() attached no stream handler"
    assert all(s is sys.stderr for s in streams)
    assert sys.stdout not in streams


def test_log_records_have_secret_values_stripped():
    log_filter = RedactingFilter(("supersecrettoken",))
    record = logging.LogRecord(
        "pmsg", logging.ERROR, __file__, 1,
        "auth failed for supersecrettoken", None, None,
    )

    log_filter.filter(record)

    assert "supersecrettoken" not in record.getMessage()
    assert "[redacted]" in record.getMessage()


def test_short_values_are_not_redacted_to_avoid_mangling_normal_text():
    log_filter = RedactingFilter(("ok",))
    record = logging.LogRecord("pmsg", logging.INFO, __file__, 1, "looks ok", None, None)

    log_filter.filter(record)

    assert record.getMessage() == "looks ok"
