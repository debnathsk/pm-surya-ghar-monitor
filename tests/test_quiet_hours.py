"""Tests for the night-mode quiet-hours window.

The window runs 23:00 to 08:00 IST: start inclusive, end exclusive, wrapping
midnight. Every boundary is pinned because an off-by-one here either wakes
the user at 23:00 or leaves them in the dark at 08:00.
"""

from datetime import datetime, timezone

import pytest

from src.quiet_hours import IST, QuietHours, is_quiet

WINDOW = QuietHours.parse(True, "23:00", "08:00")


def at(hour, minute, tz=IST):
    return datetime(2026, 12, 24, hour, minute, tzinfo=tz)


def test_the_minute_before_23_00_is_not_quiet():
    assert is_quiet(at(22, 59), WINDOW) is False


def test_23_00_is_the_first_quiet_minute():
    assert is_quiet(at(23, 0), WINDOW) is True


def test_the_window_wraps_midnight():
    assert is_quiet(at(23, 59), WINDOW) is True
    assert is_quiet(at(0, 0), WINDOW) is True
    assert is_quiet(at(0, 30), WINDOW) is True


def test_07_59_is_still_quiet_and_08_00_is_not():
    assert is_quiet(at(7, 59), WINDOW) is True
    assert is_quiet(at(8, 0), WINDOW) is False


def test_midday_is_not_quiet():
    assert is_quiet(at(12, 0), WINDOW) is False


def test_a_time_in_another_timezone_is_converted_to_ist_first():
    assert is_quiet(at(17, 30, timezone.utc), WINDOW) is True  # 23:00 IST
    assert is_quiet(at(17, 29, timezone.utc), WINDOW) is False  # 22:59 IST


def test_a_disabled_window_is_never_quiet():
    assert is_quiet(at(2, 0), QuietHours.parse(False, "23:00", "08:00")) is False


def test_a_same_day_window_is_supported():
    window = QuietHours.parse(True, "13:00", "15:00")

    assert is_quiet(at(13, 0), window) is True
    assert is_quiet(at(14, 59), window) is True
    assert is_quiet(at(15, 0), window) is False


def test_equal_start_and_end_means_never_quiet():
    window = QuietHours.parse(True, "08:00", "08:00")

    assert is_quiet(at(8, 0), window) is False
    assert is_quiet(at(2, 0), window) is False


def test_the_default_window_object_is_disabled():
    assert is_quiet(at(2, 0), QuietHours()) is False


@pytest.mark.parametrize("bad", ["8am", "25:00", "08:60", "8:00", "", "08-00"])
def test_a_malformed_time_raises_naming_the_value(bad):
    with pytest.raises(ValueError, match=repr(bad)):
        QuietHours.parse(True, bad, "08:00")


def test_a_malformed_end_time_raises_too():
    with pytest.raises(ValueError, match="'noon'"):
        QuietHours.parse(True, "23:00", "noon")


def test_a_non_string_time_raises():
    """Unquoted 23:00 in YAML loads as the integer 1380."""
    with pytest.raises(ValueError, match="1380"):
        QuietHours.parse(True, 1380, "08:00")


# --- naive datetimes ---------------------------------------------------------
# A datetime with no timezone is read by Python as the host machine's local
# time, so the window would silently shift on any machine not set to IST (a UTC
# server, a Mac that changed timezone). Refuse it instead of guessing.


def test_a_naive_datetime_is_rejected_when_night_mode_is_on():
    with pytest.raises(ValueError, match="timezone-aware"):
        is_quiet(datetime(2026, 12, 24, 2, 0), WINDOW)


def test_the_naive_datetime_error_names_the_problem():
    with pytest.raises(ValueError, match="naive"):
        is_quiet(datetime(2026, 12, 24, 2, 0), WINDOW)


def test_a_disabled_window_does_not_care_about_naive_datetimes():
    """Night mode off must never be able to fail a run."""
    window = QuietHours.parse(False, "23:00", "08:00")

    assert is_quiet(datetime(2026, 12, 24, 2, 0), window) is False


def test_a_window_with_equal_start_and_end_does_not_care_either():
    window = QuietHours.parse(True, "08:00", "08:00")

    assert is_quiet(datetime(2026, 12, 24, 2, 0), window) is False


def test_an_aware_datetime_in_ist_is_still_accepted():
    assert is_quiet(datetime(2026, 12, 24, 2, 0, tzinfo=IST), WINDOW) is True
