"""Live integration test against the real portal.

Skipped unless PMSG_LIVE=1, so the default suite stays offline and fast:

    PMSG_LIVE=1 .venv/bin/python -m pytest tests/test_website_checker_live.py -v

This is the test that proves the monitor can actually see the portal from
wherever it runs. It is exactly what the first manual GitHub Actions run
executes, because a green unit suite says nothing about CloudFront's opinion
of the runner's IP address.
"""

import os

import pytest

from src.availability_detector import AvailabilityDetector
from src.config import Settings
from src.models import PortalStatus
from src.website_checker import WebsiteChecker

pytestmark = pytest.mark.skipif(
    os.environ.get("PMSG_LIVE") != "1",
    reason="live portal test; set PMSG_LIVE=1 to run",
)


@pytest.fixture(scope="module")
def observation():
    return WebsiteChecker(Settings.load().monitoring).observe()


def test_the_public_homepage_is_reachable(observation):
    assert observation.home.reachable, observation.home.error


def test_the_consumer_registration_page_is_reachable(observation):
    assert observation.consumer.reachable, observation.consumer.error


def test_the_homepage_announcements_feed_was_captured(observation):
    assert len(observation.home.announcements) > 0


def test_the_scheme_counters_were_captured(observation):
    assert observation.home.dashboard.get("applicationCount", 0) > 0


def test_the_front_end_build_fingerprint_was_captured(observation):
    assert (observation.home.build_fingerprint or "").startswith("main.")


def test_the_registration_entry_form_renders_all_its_markers(observation):
    assert observation.consumer.form_markers == {
        "apply_heading": True,
        "mobile_input": True,
        "captcha_image": True,
        "verify_button": True,
    }


def test_the_detector_reaches_a_definite_status(observation):
    result = AvailabilityDetector().evaluate(observation)

    assert result.status is not PortalStatus.UNKNOWN, result.evidence


def test_the_open_path_works_against_real_page_data(observation):
    """Simulate a reopening using today's live observation.

    With the closure patterns removed, a real observation must come out OPEN.
    If it came out UNKNOWN instead, some positive marker is not actually being
    satisfied by the live site and a genuine reopening would be missed.
    """
    detector = AvailabilityDetector(closure_patterns=())

    result = detector.evaluate(observation)

    assert result.status is PortalStatus.OPEN, result.evidence["missing_markers"]


def test_the_status_matches_the_portals_own_words(observation):
    """As of the research in docs/phase1-research.md the portal says CLOSED."""
    result = AvailabilityDetector().evaluate(observation)

    if result.status is PortalStatus.CLOSED:
        assert result.evidence["closure_signals"]
    else:
        assert result.evidence["closure_signals"] == []
