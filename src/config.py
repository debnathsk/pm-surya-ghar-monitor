"""Configuration: behaviour from YAML, credentials from the environment.

The split is deliberate and enforced by structure - there is no code path
that reads a credential out of the YAML file, so a committed config can never
leak one.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .quiet_hours import QuietHours

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "settings.yaml"


@dataclass
class MonitoringSettings:
    interval_minutes: int = 10
    request_timeout_seconds: int = 75
    failure_threshold: int = 3
    page_retries: int = 1
    retry_base_delay_seconds: int = 5
    reverify_open: bool = True
    reverify_delay_seconds: int = 20
    home_url: str = "https://pmsuryaghar.gov.in/"
    consumer_login_url: str = "https://consumer.pmsuryaghar.gov.in/consumer/#/login"
    user_agent: str = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )


@dataclass
class TelegramSettings:
    enabled: bool = True
    periodic_interval_minutes: int = 10
    notify_on_status_change: bool = True
    notify_on_failures: bool = True
    notify_on_build_change: bool = True
    failure_cooldown_minutes: int = 180
    # The opening alert is sent this many times, to make sure one dropped
    # notification is not the only chance you get to see it. WhatsApp is
    # never repeated: it is billed per message and governed by Meta's
    # template/quality policies.
    opening_alert_repeat_count: int = 50
    opening_alert_repeat_delay_seconds: float = 1.0
    # Night mode: routine messages are held inside this window (IST).
    # Times are quoted "HH:MM" strings; see QuietHours.parse.
    quiet_hours_enabled: bool = True
    quiet_hours_start: str = "23:00"
    quiet_hours_end: str = "08:00"

    def quiet_window(self) -> QuietHours:
        return QuietHours.parse(
            self.quiet_hours_enabled, self.quiet_hours_start, self.quiet_hours_end
        )


@dataclass
class WhatsAppSettings:
    enabled: bool = True
    notify_on: list[str] = field(default_factory=lambda: ["closed_to_open"])
    template_name: str = "pmsg_applications_open"
    template_language: str = "en"
    allow_plain_text_fallback: bool = True


@dataclass
class StateSettings:
    backend: str = "github"
    branch: str = "monitor-state"
    path: str = "state.json"
    local_path: str = ".state/state.json"
    write_retries: int = 3


@dataclass
class LoggingSettings:
    level: str = "INFO"
    timezone: str = "Asia/Kolkata"


@dataclass
class Credentials:
    """Read from the environment only. Never printed, never serialised."""

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    whatsapp_access_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_recipient_number: str = ""
    github_token: str = ""
    github_repository: str = ""

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Credentials:
        src = os.environ if env is None else env
        return cls(
            telegram_bot_token=src.get("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=src.get("TELEGRAM_CHAT_ID", "").strip(),
            whatsapp_access_token=src.get("WHATSAPP_ACCESS_TOKEN", "").strip(),
            whatsapp_phone_number_id=src.get("WHATSAPP_PHONE_NUMBER_ID", "").strip(),
            whatsapp_recipient_number=src.get("WHATSAPP_RECIPIENT_NUMBER", "").strip(),
            # GITHUB_STATE_TOKEN lets you override the built-in workflow token;
            # it is not required by the chosen persistence approach.
            github_token=(
                src.get("GITHUB_STATE_TOKEN", "").strip()
                or src.get("GITHUB_TOKEN", "").strip()
            ),
            github_repository=src.get("GITHUB_REPOSITORY", "").strip(),
        )

    def secret_values(self) -> tuple[str, ...]:
        """Everything that must be scrubbed from logs."""
        return tuple(
            v for v in (
                self.telegram_bot_token,
                self.telegram_chat_id,
                self.whatsapp_access_token,
                self.whatsapp_phone_number_id,
                self.whatsapp_recipient_number,
                self.github_token,
            ) if v
        )


@dataclass
class Settings:
    monitoring: MonitoringSettings = field(default_factory=MonitoringSettings)
    telegram: TelegramSettings = field(default_factory=TelegramSettings)
    whatsapp: WhatsAppSettings = field(default_factory=WhatsAppSettings)
    state: StateSettings = field(default_factory=StateSettings)
    logging: LoggingSettings = field(default_factory=LoggingSettings)

    @classmethod
    def load(cls, path: str | Path | None = None) -> Settings:
        config_path = Path(path or os.environ.get("PMSG_CONFIG") or DEFAULT_CONFIG_PATH)
        if not config_path.exists():
            raise FileNotFoundError(f"configuration file not found: {config_path}")
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Settings:
        monitoring_raw = dict(raw.get("monitoring") or {})
        urls = dict(monitoring_raw.pop("urls", None) or {})
        user_agent = monitoring_raw.pop("user_agent", None)

        monitoring = _build(MonitoringSettings, monitoring_raw)
        if urls.get("home"):
            monitoring.home_url = urls["home"]
        if urls.get("consumer_login"):
            monitoring.consumer_login_url = urls["consumer_login"]
        if user_agent:
            monitoring.user_agent = " ".join(str(user_agent).split())

        notifications = raw.get("notifications") or {}
        settings = cls(
            monitoring=monitoring,
            telegram=_build(TelegramSettings, notifications.get("telegram")),
            whatsapp=_build(WhatsAppSettings, notifications.get("whatsapp")),
            state=_build(StateSettings, raw.get("state")),
            logging=_build(LoggingSettings, raw.get("logging")),
        )
        # Fail at load, not at 23:00: a malformed or unquoted time must never
        # leave night mode silently misconfigured.
        settings.telegram.quiet_window()
        return settings


def _build(cls, data: dict[str, Any] | None):
    """Instantiate a settings dataclass, ignoring keys it does not declare."""
    known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
    return cls(**{k: v for k, v in (data or {}).items() if k in known})
