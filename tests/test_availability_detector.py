"""Tests for turning a raw page observation into a portal status.

Every test builds an Observation the way website_checker would produce one,
then asserts on the status the detector derives. No browser, no network.
"""

import pytest

from src.availability_detector import AvailabilityDetector
from src.models import HostObservation, Observation, PortalStatus

CLOSURE_BANNER = (
    "Portal is now closed for accepting new Applications. "
    "Once the slots are available, notification will be published."
)

HEALTHY_ANNOUNCEMENTS_OPEN = [
    "Call for proposal (CfP) for Innovative DERMS Projects through DISCOMs.",
    "All stakeholders are hereby notified that applications having a confidence "
    "score below 70% shall not be redeemed directly.",
]

HEALTHY_DASHBOARD = {"applicationCount": 9531102, "houseHoldNumber": 7484395}

FULL_FORM_MARKERS = {
    "apply_heading": True,
    "mobile_input": True,
    "captcha_image": True,
    "verify_button": True,
}


def make_observation(
    *,
    home_marquees=None,
    consumer_marquees=None,
    announcements=None,
    dashboard=None,
    menu_items=None,
    form_markers=None,
    home_reachable=True,
    consumer_reachable=True,
    home_error=None,
    consumer_error=None,
):
    """Build an Observation, defaulting every field to a healthy OPEN portal."""
    return Observation(
        checked_at="2026-12-23T10:00:00+05:30",
        home=HostObservation(
            reachable=home_reachable,
            error=home_error,
            marquee_texts=[] if home_marquees is None else home_marquees,
            menu_items=["Consumer", "Vendor", "Discom"] if menu_items is None else menu_items,
            announcements=(
                HEALTHY_ANNOUNCEMENTS_OPEN if announcements is None else announcements
            ),
            dashboard=HEALTHY_DASHBOARD if dashboard is None else dashboard,
            build_fingerprint="main.677b5b4f67c9eea8.js",
        ),
        consumer=HostObservation(
            reachable=consumer_reachable,
            error=consumer_error,
            marquee_texts=[] if consumer_marquees is None else consumer_marquees,
            form_markers=FULL_FORM_MARKERS if form_markers is None else form_markers,
        ),
    )


def detect(observation):
    return AvailabilityDetector().evaluate(observation)


# --- CLOSED -----------------------------------------------------------------


def test_closure_marquee_on_homepage_reports_closed():
    result = detect(make_observation(home_marquees=[CLOSURE_BANNER]))

    assert result.status is PortalStatus.CLOSED


def test_closure_marquee_on_consumer_page_reports_closed():
    result = detect(make_observation(consumer_marquees=[CLOSURE_BANNER]))

    assert result.status is PortalStatus.CLOSED


def test_closure_announcement_alone_reports_closed():
    """The admin-editable feed can still say closed after the banner is removed."""
    result = detect(
        make_observation(
            announcements=["PMSG:MBY New applications paused, MNRE taking steps to "
                           "remove stagnant applications."]
        )
    )

    assert result.status is PortalStatus.CLOSED


def test_reworded_closure_banner_still_reports_closed():
    result = detect(
        make_observation(home_marquees=["The portal is not accepting new applications."])
    )

    assert result.status is PortalStatus.CLOSED


def test_closed_result_records_which_signal_matched():
    result = detect(make_observation(home_marquees=[CLOSURE_BANNER]))

    assert "home_marquee" in result.evidence["closure_signals"]
    assert CLOSURE_BANNER[:40].lower() in result.evidence["matched_text"][0].lower()


# --- OPEN -------------------------------------------------------------------


def test_healthy_portal_with_no_closure_text_reports_open():
    result = detect(make_observation())

    assert result.status is PortalStatus.OPEN


def test_open_result_records_the_signals_it_relied_on():
    result = detect(make_observation())

    assert result.evidence["announcements_count"] == 2
    assert result.evidence["registration_form_complete"] is True
    assert result.evidence["build_fingerprint"] == "main.677b5b4f67c9eea8.js"


def test_evidence_includes_all_three_scheme_counters_the_portal_itself_displays():
    """The homepage's own dashboard shows Total Application, Total RTS
    Installations and Household Benefitted side by side; the monitor should
    be able to report all three, not just two of them."""
    result = detect(make_observation(
        dashboard={
            "applicationCount": 9531102,
            "houseHoldNumber": 7484395,
            "installationCount": 6376568,
        }
    ))

    assert result.evidence["application_count"] == 9531102
    assert result.evidence["installation_count"] == 6376568
    assert result.evidence["household_count"] == 7484395


def test_unrelated_use_of_the_word_closed_does_not_report_closed():
    """Vendor registration being closed says nothing about consumer applications."""
    result = detect(
        make_observation(
            announcements=["New vendor registration for all categories under PM Surya "
                           "Ghar: Muft Bijli Yojana has been closed."]
        )
    )

    assert result.status is PortalStatus.OPEN


# --- UNKNOWN ----------------------------------------------------------------


def test_unreachable_homepage_reports_unknown():
    result = detect(
        make_observation(home_reachable=False, home_error="net::ERR_CONNECTION_TIMED_OUT")
    )

    assert result.status is PortalStatus.UNKNOWN


def test_unreachable_consumer_host_reports_unknown():
    result = detect(make_observation(consumer_reachable=False, consumer_error="403"))

    assert result.status is PortalStatus.UNKNOWN


def test_missing_navigation_menu_reports_unknown_not_open():
    """A half-rendered or redesigned page must never read as OPEN."""
    result = detect(make_observation(menu_items=[]))

    assert result.status is PortalStatus.UNKNOWN


def test_empty_announcements_feed_reports_unknown_not_open():
    """An empty array means the API failed or changed shape, not that it opened."""
    result = detect(make_observation(announcements=[]))

    assert result.status is PortalStatus.UNKNOWN


def test_missing_dashboard_counters_report_unknown_not_open():
    result = detect(make_observation(dashboard={}))

    assert result.status is PortalStatus.UNKNOWN


def test_registration_form_missing_its_captcha_reports_unknown_not_open():
    result = detect(
        make_observation(
            form_markers={**FULL_FORM_MARKERS, "captcha_image": False}
        )
    )

    assert result.status is PortalStatus.UNKNOWN


def test_unknown_result_explains_which_marker_was_missing():
    result = detect(make_observation(menu_items=[]))

    assert "home_menu_rendered" in result.evidence["missing_markers"]


def test_closure_text_wins_even_when_a_sanity_marker_is_missing():
    """Degraded rendering plus an explicit closure notice is still CLOSED."""
    result = detect(make_observation(home_marquees=[CLOSURE_BANNER], dashboard={}))

    assert result.status is PortalStatus.CLOSED


# --- announcements fallback -------------------------------------------------
# Both hosts fetch the same announcements feed, so a degraded homepage render
# should not cost us the signal entirely.


def test_announcements_from_the_consumer_host_are_used_when_the_homepage_feed_is_empty():
    observation = make_observation(announcements=[])
    observation.consumer.announcements = HEALTHY_ANNOUNCEMENTS_OPEN

    result = detect(observation)

    assert result.status is PortalStatus.OPEN
    assert result.evidence["announcements_count"] == 2


def test_a_closure_notice_is_found_in_the_consumer_hosts_announcements_feed():
    observation = make_observation(announcements=[])
    observation.consumer.announcements = [CLOSURE_BANNER]

    result = detect(observation)

    assert result.status is PortalStatus.CLOSED


def test_the_homepage_feed_is_preferred_when_both_hosts_returned_one():
    observation = make_observation(announcements=["only on home"])
    observation.consumer.announcements = ["a", "b", "c"]

    result = detect(observation)

    assert result.evidence["announcements_count"] == 1


# --- normalisation ----------------------------------------------------------


@pytest.mark.parametrize(
    "banner",
    [
        "PORTAL IS NOW CLOSED FOR ACCEPTING NEW APPLICATIONS.",
        "Portal   is  now\n closed for accepting   new applications.",
        "<b>Portal is now closed for accepting new Applications.</b>",
    ],
)
def test_closure_phrase_is_matched_regardless_of_case_spacing_or_markup(banner):
    result = detect(make_observation(home_marquees=[banner]))

    assert result.status is PortalStatus.CLOSED
