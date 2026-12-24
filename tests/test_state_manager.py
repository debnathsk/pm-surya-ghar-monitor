"""Tests for persistent monitoring state.

Each GitHub Actions run is a fresh process, so every fact the notification
rules depend on has to survive in a store. These tests simulate independent
runs by constructing a new store object per "run" over the same backing data.
"""

import json

import pytest

from src.models import PortalStatus
from src.state_manager import (
    ConcurrentUpdateError,
    GitHubContentsStateStore,
    LocalFileStateStore,
    MonitorState,
)

# --- the state record -------------------------------------------------------


def test_fresh_state_has_no_recorded_status():
    state = MonitorState()

    assert state.last_status is None
    assert state.consecutive_failures == 0
    assert state.open_alert_episode is None


def test_state_survives_a_json_round_trip():
    state = MonitorState(
        last_status=PortalStatus.CLOSED.value,
        last_status_since="2026-12-23T10:00:00+05:30",
        last_successful_check_at="2026-12-23T10:05:00+05:30",
        last_periodic_notification_at="2026-12-23T09:40:00+05:30",
        last_open_alert_at=None,
        last_close_alert_at="2026-11-01T00:00:00+05:30",
        last_error_alert_at=None,
        consecutive_failures=2,
        last_build_fingerprint="main.677b5b4f67c9eea8.js",
        open_alert_episode=None,
    )

    restored = MonitorState.from_dict(json.loads(json.dumps(state.to_dict())))

    assert restored == state


def test_unrecognised_keys_in_stored_state_are_ignored():
    """A newer version of the monitor may have written fields we do not know."""
    restored = MonitorState.from_dict(
        {"last_status": "CLOSED", "some_future_field": "whatever"}
    )

    assert restored.last_status == "CLOSED"


def test_state_from_empty_document_is_the_default_state():
    assert MonitorState.from_dict({}) == MonitorState()


# --- local file store -------------------------------------------------------


def test_reading_a_store_with_no_file_yields_default_state(tmp_path):
    store = LocalFileStateStore(tmp_path / "state.json")

    state, revision = store.read()

    assert state == MonitorState()
    assert revision is None


def test_state_written_by_one_run_is_visible_to_the_next(tmp_path):
    path = tmp_path / "state.json"

    first_run = LocalFileStateStore(path)
    state, revision = first_run.read()
    state.last_status = PortalStatus.CLOSED.value
    state.consecutive_failures = 1
    first_run.write(state, revision)

    second_run = LocalFileStateStore(path)
    reloaded, _ = second_run.read()

    assert reloaded.last_status == "CLOSED"
    assert reloaded.consecutive_failures == 1


def test_writing_over_a_concurrently_changed_file_is_rejected(tmp_path):
    """Two overlapping runs must not silently clobber each other's state."""
    path = tmp_path / "state.json"
    store = LocalFileStateStore(path)
    state, _ = store.read()
    store.write(state, None)

    run_a_state, run_a_revision = store.read()
    run_b_state, run_b_revision = store.read()

    run_b_state.last_status = "OPEN"
    store.write(run_b_state, run_b_revision)

    run_a_state.last_status = "CLOSED"
    with pytest.raises(ConcurrentUpdateError):
        store.write(run_a_state, run_a_revision)


# --- GitHub contents store --------------------------------------------------


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = json.dumps(self._payload)

    def json(self):
        return self._payload


class FakeGitHub:
    """Minimal stand-in for requests.Session, recording every call."""

    def __init__(self, responses):
        self.responses = responses  # list of (method, url_fragment) -> FakeResponse
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, "kwargs": kwargs})
        for want_method, fragment, response in self.responses:
            if method == want_method and fragment in url:
                return response
        raise AssertionError(f"unexpected call {method} {url}")


def b64(payload):
    import base64

    return base64.b64encode(json.dumps(payload).encode()).decode()


def make_store(session):
    return GitHubContentsStateStore(
        repo="me/pm-surya-ghar-monitor",
        branch="monitor-state",
        path="state.json",
        token="t0ken",
        session=session,
    )


def test_github_store_decodes_the_stored_state_and_returns_its_sha():
    session = FakeGitHub([
        ("GET", "/contents/state.json", FakeResponse(
            200, {"content": b64({"last_status": "CLOSED"}), "sha": "abc123"}
        )),
    ])

    state, revision = make_store(session).read()

    assert state.last_status == "CLOSED"
    assert revision == "abc123"


def test_github_store_reads_from_the_state_branch_not_the_default_branch():
    session = FakeGitHub([
        ("GET", "/contents/state.json", FakeResponse(
            200, {"content": b64({}), "sha": "abc123"}
        )),
    ])

    make_store(session).read()

    assert session.calls[0]["kwargs"]["params"] == {"ref": "monitor-state"}


def test_github_store_treats_a_missing_file_as_default_state():
    session = FakeGitHub([
        ("GET", "/contents/state.json", FakeResponse(404, {"message": "Not Found"})),
    ])

    state, revision = make_store(session).read()

    assert state == MonitorState()
    assert revision is None


def test_github_store_sends_the_sha_so_the_write_is_compare_and_swap():
    session = FakeGitHub([
        ("PUT", "/contents/state.json", FakeResponse(200, {"content": {"sha": "def456"}})),
    ])

    new_revision = make_store(session).write(MonitorState(last_status="OPEN"), "abc123")

    body = session.calls[0]["kwargs"]["json"]
    assert body["sha"] == "abc123"
    assert body["branch"] == "monitor-state"
    assert new_revision == "def456"


def test_github_store_omits_the_sha_when_creating_the_file():
    session = FakeGitHub([
        ("PUT", "/contents/state.json", FakeResponse(201, {"content": {"sha": "def456"}})),
    ])

    make_store(session).write(MonitorState(), None)

    assert "sha" not in session.calls[0]["kwargs"]["json"]


def test_github_store_raises_on_a_conflicting_write():
    """409 means another run updated the file first; our decision is stale."""
    session = FakeGitHub([
        ("PUT", "/contents/state.json", FakeResponse(409, {"message": "is at ..."})),
    ])

    with pytest.raises(ConcurrentUpdateError):
        make_store(session).write(MonitorState(), "abc123")


def test_github_store_never_puts_the_token_in_the_url():
    session = FakeGitHub([
        ("GET", "/contents/state.json", FakeResponse(200, {"content": b64({}), "sha": "s"})),
    ])

    make_store(session).read()

    assert "t0ken" not in session.calls[0]["url"]
    assert session.calls[0]["kwargs"]["headers"]["Authorization"] == "Bearer t0ken"


def test_ensure_branch_does_nothing_when_the_branch_exists():
    session = FakeGitHub([
        ("GET", "/git/ref/heads/monitor-state", FakeResponse(200, {"object": {"sha": "s"}})),
    ])

    make_store(session).ensure_branch()

    assert [c["method"] for c in session.calls] == ["GET"]


def test_ensure_branch_creates_an_orphan_branch_when_missing():
    session = FakeGitHub([
        ("GET", "/git/ref/heads/monitor-state", FakeResponse(404, {})),
        ("POST", "/git/trees", FakeResponse(201, {"sha": "tree1"})),
        ("POST", "/git/commits", FakeResponse(201, {"sha": "commit1"})),
        ("POST", "/git/refs", FakeResponse(201, {})),
    ])

    make_store(session).ensure_branch()

    commit_call = next(c for c in session.calls if c["url"].endswith("/git/commits"))
    assert commit_call["kwargs"]["json"]["parents"] == []
    ref_call = next(c for c in session.calls if c["url"].endswith("/git/refs"))
    assert ref_call["kwargs"]["json"] == {"ref": "refs/heads/monitor-state", "sha": "commit1"}


def test_state_saved_before_the_owed_closing_alert_existed_loads_as_not_owed():
    """The monitor-state branch already holds state written by older code."""
    restored = MonitorState.from_dict({"last_status": "CLOSED"})

    assert restored.close_alert_pending is False
