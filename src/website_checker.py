"""Loads the portal in a real browser and reports what rendered.

Why a browser at all: ``pmsuryaghar.gov.in`` is an Angular SPA whose HTML
shell is 5.7 KB of ``<app-root></app-root>``. Nothing is server-rendered, so a
plain HTTP fetch sees no status information whatsoever.

Why not call the JSON APIs directly: every API request carries an
``Authorization`` bearer obtained from an encrypted ``crd`` blob plus a signed
``x-ts`` header, both computed by obfuscated client-side JavaScript.
Reimplementing those would mean circumventing an access-control mechanism.
Instead this module loads the real pages and reads the responses the site
itself requests, which is an ordinary browser visit.

This module only *observes*. Every judgement lives in ``availability_detector``.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from .config import MonitoringSettings
from .logger import get_logger, now_ist
from .models import HostObservation, Observation

log = get_logger("checker")

ANNOUNCEMENTS_PATH = "/api/announcements"
DASHBOARD_PATH = "/api/dashboard/info"
CAPTCHA_PATH = "/captcha/generate-captcha"

# "Angular has rendered something substantial", rather than any one
# selector. Reachability is a transport question; whether the right elements
# rendered is a detection question, and belongs to availability_detector.
RENDERED_PREDICATE = "() => (document.body.innerText || '').length > 500"

# Navigation labels, present once the shared site header hydrates.
MENU_SCRIPT = """() => [...document.querySelectorAll('li[role=menuitem]')]
    .map(li => (li.getAttribute('aria-label') || '').trim())
    .filter(Boolean)"""

MARQUEE_SCRIPT = """() => [...document.querySelectorAll('marquee')]
    .map(m => (m.innerText || m.textContent || '').trim())
    .filter(Boolean)"""

# The original <script src="main.<hash>.js"> survives Angular bootstrapping.
BUILD_SCRIPT = """() => {
    const s = [...document.querySelectorAll('script[src]')]
        .map(e => e.getAttribute('src'))
        .find(src => src && src.includes('main.') && src.endsWith('.js'));
    return s ? s.split('/').pop() : null;
}"""

FORM_SCRIPT = """() => {
    const text = (document.body.innerText || '').toLowerCase();
    const inputs = [...document.querySelectorAll('input')];
    const buttons = [...document.querySelectorAll('button')];
    const placeholder = p => (p || '').toLowerCase();
    return {
        apply_heading: text.includes('apply for rooftop solar'),
        mobile_input: inputs.some(i => placeholder(i.getAttribute('placeholder'))
            .includes('mobile number')),
        captcha_dom: text.includes('human check')
            || inputs.some(i => placeholder(i.getAttribute('placeholder')).includes('captcha')),
        verify_button: buttons.some(b => (b.innerText || '').trim().toLowerCase() === 'verify')
    };
}"""


class WebsiteChecker:
    """Produces one :class:`Observation` per :meth:`observe` call."""

    def __init__(
        self,
        settings: MonitoringSettings,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self._sleep = sleeper

    # -- public ------------------------------------------------------------

    def observe(self) -> Observation:
        checked_at = now_ist().isoformat()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                args=["--disable-dev-shm-usage", "--no-sandbox"]
            )
            try:
                context = browser.new_context(
                    user_agent=self.settings.user_agent,
                    viewport={"width": 1440, "height": 1400},
                    locale="en-IN",
                )
                try:
                    home = self._with_retries(lambda: self._observe_home(context))
                    consumer = self._with_retries(lambda: self._observe_consumer(context))
                finally:
                    context.close()
            finally:
                browser.close()
        return Observation(checked_at=checked_at, home=home, consumer=consumer)

    # -- retry wrapper -----------------------------------------------------

    def _with_retries(self, work: Callable[[], HostObservation]) -> HostObservation:
        attempts = max(1, self.settings.page_retries + 1)
        observation = HostObservation(reachable=False, error="no attempt made")
        for attempt in range(1, attempts + 1):
            observation = work()
            if observation.reachable:
                return observation
            log.warning(
                "page check attempt %s/%s failed: %s", attempt, attempts, observation.error
            )
            if attempt < attempts:
                self._sleep(self.settings.retry_base_delay_seconds * (2 ** (attempt - 1)))
        return observation

    # -- per-page observers -------------------------------------------------

    def _observe_home(self, context: Any) -> HostObservation:
        url = self.settings.home_url
        captured: dict[str, Any] = {}
        page = context.new_page()
        page.on("response", _json_capturer(captured))
        try:
            response = page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=self.settings.request_timeout_seconds * 1000,
            )
            # networkidle never settles here: the chat widget and the ArcGIS
            # map keep polling. Wait for Angular to put real content on the
            # page instead. Deliberately not a specific selector: if the menu
            # fails to render we still want to read the banner, and let the
            # detector call the missing marker UNKNOWN.
            page.wait_for_function(
                RENDERED_PREDICATE,
                timeout=self.settings.request_timeout_seconds * 1000,
            )
            # Give the header's own API calls a moment to land.
            page.wait_for_timeout(4000)

            return HostObservation(
                reachable=True,
                url=url,
                http_status=response.status if response else None,
                marquee_texts=page.evaluate(MARQUEE_SCRIPT),
                menu_items=page.evaluate(MENU_SCRIPT),
                announcements=_as_text_list(captured.get("announcements")),
                dashboard=_first_dashboard_row(captured.get("dashboard")),
                build_fingerprint=page.evaluate(BUILD_SCRIPT),
            )
        except (PlaywrightTimeout, PlaywrightError) as exc:
            return HostObservation(reachable=False, url=url, error=_describe(exc))
        except Exception as exc:  # noqa: BLE001
            return HostObservation(reachable=False, url=url, error=_describe(exc))
        finally:
            page.close()

    def _observe_consumer(self, context: Any) -> HostObservation:
        url = self.settings.consumer_login_url
        captured: dict[str, Any] = {}
        page = context.new_page()
        page.on("response", _json_capturer(captured))
        try:
            response = page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=self.settings.request_timeout_seconds * 1000,
            )
            page.wait_for_function(
                RENDERED_PREDICATE,
                timeout=self.settings.request_timeout_seconds * 1000,
            )
            page.wait_for_timeout(3000)

            markers = page.evaluate(FORM_SCRIPT)
            return HostObservation(
                reachable=True,
                url=url,
                http_status=response.status if response else None,
                marquee_texts=page.evaluate(MARQUEE_SCRIPT),
                menu_items=page.evaluate(MENU_SCRIPT),
                announcements=_as_text_list(captured.get("announcements")),
                form_markers={
                    "apply_heading": bool(markers.get("apply_heading")),
                    "mobile_input": bool(markers.get("mobile_input")),
                    # Either the CAPTCHA endpoint answered or its field rendered.
                    "captcha_image": bool(
                        captured.get("captcha") or markers.get("captcha_dom")
                    ),
                    "verify_button": bool(markers.get("verify_button")),
                },
            )
        except (PlaywrightTimeout, PlaywrightError) as exc:
            return HostObservation(reachable=False, url=url, error=_describe(exc))
        except Exception as exc:  # noqa: BLE001
            return HostObservation(reachable=False, url=url, error=_describe(exc))
        finally:
            page.close()


# -- response capture --------------------------------------------------------


def _json_capturer(sink: dict[str, Any]) -> Callable[[Any], None]:
    """Record the site's own API responses as the page requests them."""

    def on_response(response: Any) -> None:
        url = response.url
        try:
            if ANNOUNCEMENTS_PATH in url:
                sink["announcements"] = json.loads(response.text())
            elif DASHBOARD_PATH in url:
                sink["dashboard"] = json.loads(response.text())
            elif CAPTCHA_PATH in url:
                sink["captcha"] = response.status == 200
        except Exception:  # noqa: BLE001 - a body we cannot read is simply absent
            return

    return on_response


def _as_text_list(payload: Any) -> list[str]:
    if isinstance(payload, list):
        return [str(item) for item in payload if isinstance(item, (str, int, float))]
    return []


def _first_dashboard_row(payload: Any) -> dict[str, Any]:
    """``/api/dashboard/info`` returns a single-element array."""
    if isinstance(payload, list) and payload and isinstance(payload[0], dict):
        return payload[0]
    if isinstance(payload, dict):
        return payload
    return {}


def _describe(exc: Exception) -> str:
    text = str(exc).strip().splitlines()
    first = text[0] if text else type(exc).__name__
    return f"{type(exc).__name__}: {first}"[:300]
