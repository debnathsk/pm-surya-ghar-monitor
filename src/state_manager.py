"""Persistent monitoring state.

Every GitHub Actions run is a fresh process, so the facts the notification
rules depend on (what the status was last time, when we last messaged you,
whether the opening alert already went out) must live outside the process.

Two stores implement the same contract:

* :class:`LocalFileStateStore`      - a JSON file, for local runs and tests.
* :class:`GitHubContentsStateStore` - a JSON file on a dedicated orphan branch
  of the repository, read and written through the GitHub Contents API.

Both use optimistic concurrency. ``read`` hands back an opaque revision and
``write`` only succeeds if that revision is still current, which is what stops
two overlapping workflow runs from clobbering each other and double-alerting.

The stored document contains statuses, timestamps and detection evidence.
It contains no credentials and no personal data, which matters because on a
public repository this branch is world-readable.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Protocol

SCHEMA_VERSION = 1
GITHUB_API = "https://api.github.com"


class ConcurrentUpdateError(RuntimeError):
    """Raised when the state changed underneath us between read and write."""


class StateStoreError(RuntimeError):
    """Raised when the state backend is unusable (auth, network, bad response)."""


@dataclass
class MonitorState:
    """Everything that must outlive a single workflow run."""

    schema_version: int = SCHEMA_VERSION

    # Last status we are confident about. UNKNOWN runs never overwrite this,
    # so a transient outage cannot look like a status change.
    last_status: str | None = None
    last_status_since: str | None = None

    last_successful_check_at: str | None = None
    last_periodic_notification_at: str | None = None
    last_open_alert_at: str | None = None
    last_close_alert_at: str | None = None
    last_error_alert_at: str | None = None

    consecutive_failures: int = 0

    # Front end build fingerprint. The closure banner is compiled into the
    # Angular bundle, so a change here means something was redeployed.
    last_build_fingerprint: str | None = None

    # Identifies the current "portal is open" episode. While this is set, the
    # Telegram opening alert has already gone out and must not be repeated.
    open_alert_episode: str | None = None

    # The WhatsApp leg is tracked separately so that a failed critical send
    # can be retried on the next run without resending the Telegram message.
    whatsapp_open_alert_pending: bool = False

    # A closing alert held by night mode. The status change is recorded
    # straight away, so by 08:00 the stored status already matches and the
    # change would never be seen again. This marker carries the debt to the
    # first run after the quiet window.
    close_alert_pending: bool = False
    whatsapp_open_alert_sent_at: str | None = None

    last_evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> MonitorState:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in known})


class StateStore(Protocol):
    def read(self) -> tuple[MonitorState, str | None]: ...

    def write(self, state: MonitorState, revision: str | None) -> str | None: ...


def _serialise(state: MonitorState) -> str:
    return json.dumps(state.to_dict(), indent=2, sort_keys=True) + "\n"


class LocalFileStateStore:
    """JSON file on disk. Revision is a content hash."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def read(self) -> tuple[MonitorState, str | None]:
        if not self.path.exists():
            return MonitorState(), None
        raw = self.path.read_text(encoding="utf-8")
        try:
            data = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError as exc:
            raise StateStoreError(f"state file {self.path} is not valid JSON: {exc}") from exc
        return MonitorState.from_dict(data), self._revision(raw)

    def write(self, state: MonitorState, revision: str | None) -> str | None:
        current = self.path.read_text(encoding="utf-8") if self.path.exists() else None
        current_revision = self._revision(current) if current is not None else None
        if current_revision != revision:
            raise ConcurrentUpdateError(
                f"state file changed since it was read "
                f"(expected revision {revision}, found {current_revision})"
            )
        payload = _serialise(state)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(payload, encoding="utf-8")
        return self._revision(payload)

    @staticmethod
    def _revision(content: str) -> str:
        return hashlib.sha256(content.encode("utf-8")).hexdigest()


class GitHubContentsStateStore:
    """State as a file on a dedicated branch, via the GitHub Contents API.

    Why this and not the alternatives:

    * **Actions cache** is evictable and scoped per branch. Losing state would
      silently re-arm the opening alert. Wrong tool.
    * **Artifacts** expire and have no read-modify-write primitive.
    * **A Gist** needs a personal access token with account-wide gist scope.
    * **git push from the runner** works, but the Contents API gives a real
      compare-and-swap: a ``PUT`` carrying a stale blob sha is rejected with
      409 instead of racing.

    This store needs only the workflow's built-in ``GITHUB_TOKEN`` with
    ``permissions: contents: write`` - no extra secret.
    """

    def __init__(
        self,
        repo: str,
        branch: str,
        path: str,
        token: str,
        session: Any | None = None,
        timeout: int = 30,
    ) -> None:
        self.repo = repo
        self.branch = branch
        self.path = path
        self._token = token
        self.timeout = timeout
        if session is None:
            import requests

            session = requests.Session()
        self._session = session

    # -- plumbing ----------------------------------------------------------

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _call(self, method: str, path: str, **kwargs: Any):
        return self._session.request(
            method,
            f"{GITHUB_API}/repos/{self.repo}{path}",
            headers=self._headers,
            timeout=self.timeout,
            **kwargs,
        )

    # -- branch bootstrap --------------------------------------------------

    def ensure_branch(self) -> None:
        """Create the state branch as an orphan commit if it does not exist."""
        probe = self._call("GET", f"/git/ref/heads/{self.branch}")
        if probe.status_code == 200:
            return
        if probe.status_code != 404:
            raise StateStoreError(
                f"could not check branch {self.branch}: HTTP {probe.status_code}"
            )

        tree = self._call("POST", "/git/trees", json={
            "tree": [{
                "path": self.path,
                "mode": "100644",
                "type": "blob",
                "content": _serialise(MonitorState()),
            }]
        })
        if tree.status_code not in (200, 201):
            raise StateStoreError(f"could not create state tree: HTTP {tree.status_code}")

        commit = self._call("POST", "/git/commits", json={
            "message": "Initialise monitor state branch",
            "tree": tree.json()["sha"],
            "parents": [],
        })
        if commit.status_code not in (200, 201):
            raise StateStoreError(f"could not create state commit: HTTP {commit.status_code}")

        ref = self._call("POST", "/git/refs", json={
            "ref": f"refs/heads/{self.branch}",
            "sha": commit.json()["sha"],
        })
        if ref.status_code not in (200, 201):
            raise StateStoreError(f"could not create state branch: HTTP {ref.status_code}")

    # -- contract ----------------------------------------------------------

    def read(self) -> tuple[MonitorState, str | None]:
        response = self._call(
            "GET", f"/contents/{self.path}", params={"ref": self.branch}
        )
        if response.status_code == 404:
            return MonitorState(), None
        if response.status_code != 200:
            raise StateStoreError(
                f"could not read state: HTTP {response.status_code} {response.text[:200]}"
            )
        payload = response.json()
        raw = base64.b64decode(payload["content"]).decode("utf-8")
        try:
            data = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError as exc:
            raise StateStoreError(f"stored state is not valid JSON: {exc}") from exc
        return MonitorState.from_dict(data), payload["sha"]

    def write(self, state: MonitorState, revision: str | None) -> str | None:
        body: dict[str, Any] = {
            "message": f"monitor: {state.last_status or 'bootstrap'} "
                       f"@ {state.last_successful_check_at or 'n/a'}",
            "content": base64.b64encode(_serialise(state).encode("utf-8")).decode("ascii"),
            "branch": self.branch,
        }
        if revision is not None:
            body["sha"] = revision

        response = self._call("PUT", f"/contents/{self.path}", json=body)
        if response.status_code == 409:
            raise ConcurrentUpdateError(
                "state was updated by another run between read and write"
            )
        if response.status_code == 422 and revision is not None:
            # GitHub also uses 422 for "sha does not match".
            raise ConcurrentUpdateError(
                f"state write rejected as stale: {response.text[:200]}"
            )
        if response.status_code not in (200, 201):
            raise StateStoreError(
                f"could not write state: HTTP {response.status_code} {response.text[:200]}"
            )
        return response.json().get("content", {}).get("sha")
