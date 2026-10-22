"""HTTP client and local session storage.

Port of `cli/src/api.js` and `cli/src/config.js`.

The session file location and shape are unchanged (`~/.nexus/session.json`) so
an operator who used the baseline CLI stays logged in after the port.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

CONFIG_DIR = Path(os.path.expanduser("~")) / ".nexus"
SESSION_FILE = CONFIG_DIR / "session.json"

DEFAULT_TIMEOUT = 15.0


class NexusError(RuntimeError):
    """An API call failed."""


def get_api_url() -> str:
    """Base URL of the NEXUS API."""
    return (
        os.environ.get("NEXUS_API_URL")
        or os.environ.get("NEXUS_GATEWAY_URL")
        or "http://localhost:8000"
    ).rstrip("/")


# ---------------------------------------------------------------------------
# Session storage
# ---------------------------------------------------------------------------

def save_session(session_id: str, user: dict[str, Any]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "sessionId": session_id,
        "user": user,
        "gateway": get_api_url(),
        "savedAt": datetime.now(timezone.utc).isoformat(),
    }
    SESSION_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def load_session() -> dict[str, Any] | None:
    if not SESSION_FILE.exists():
        return None
    try:
        return json.loads(SESSION_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def clear_session() -> None:
    if SESSION_FILE.exists():
        try:
            SESSION_FILE.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

class NexusClient:
    """Thin wrapper over the NEXUS HTTP API.

    By default the client's session comes from the local session file, so the
    CLI behaves like the operator it is logged in as. An explicit
    `session_id` overrides that — used by the test suite and by anything
    acting on behalf of a specific operator.
    """

    def __init__(self, base_url: str | None = None, timeout: float = DEFAULT_TIMEOUT,
                 session_id: str | None = None, use_local_session: bool = True):
        self.base_url = (base_url or get_api_url()).rstrip("/")
        self.session_id = session_id
        self.use_local_session = use_local_session
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "NexusClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- plumbing ---------------------------------------------------------

    def request(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        session_id = self.session_id
        if session_id is None and self.use_local_session:
            session = load_session()
            session_id = session.get("sessionId") if session else None

        headers = dict(kwargs.pop("headers", {}) or {})
        if session_id:
            headers.setdefault("X-Session-Id", session_id)
            headers.setdefault("Authorization", f"Bearer {session_id}")

        try:
            response = self._client.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise NexusError(
                f"cannot reach the NEXUS API at {self.base_url} ({exc}). "
                "Start it with 'nexus up' or 'nexus api'."
            ) from exc

        try:
            data = response.json()
        except ValueError:
            data = {}

        if not response.is_success:
            detail = data.get("error") or data.get("detail") or f"HTTP {response.status_code}"
            raise NexusError(str(detail))

        return data

    def get(self, path: str, **kwargs) -> dict[str, Any]:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs) -> dict[str, Any]:
        return self.request("POST", path, **kwargs)

    def patch(self, path: str, **kwargs) -> dict[str, Any]:
        return self.request("PATCH", path, **kwargs)

    # -- resources --------------------------------------------------------

    def health(self) -> dict[str, Any]:
        return self.get("/api/health")

    def register(self, email: str, password: str, name: str, role: str) -> dict[str, Any]:
        return self.post(
            "/api/auth/register",
            json={"email": email, "password": password, "name": name, "role": role},
        )

    def login(self, email: str, password: str) -> dict[str, Any]:
        return self.post("/api/auth/login", json={"email": email, "password": password})

    def logout(self) -> dict[str, Any]:
        return self.post("/api/auth/logout")

    def whoami(self) -> dict[str, Any]:
        return self.get("/api/auth/me")

    def services(self) -> dict[str, Any]:
        return self.get("/api/services")

    def incidents(self, **params) -> dict[str, Any]:
        clean = {k: v for k, v in params.items() if v is not None}
        return self.get("/api/incidents", params=clean)

    def incident(self, incident_id: str) -> dict[str, Any]:
        return self.get(f"/api/incidents/{incident_id}")

    def create_incident(self, **body) -> dict[str, Any]:
        return self.post("/api/incidents", json=body)

    def stats(self) -> dict[str, Any]:
        return self.get("/api/admin/stats")

    def seed(self) -> dict[str, Any]:
        return self.post("/api/admin/seed")

    # -- actions -----------------------------------------------------------

    def actions(self, **params) -> dict[str, Any]:
        clean = {k: v for k, v in params.items() if v is not None}
        return self.get("/api/actions", params=clean)

    def action(self, action_id: str) -> dict[str, Any]:
        return self.get(f"/api/actions/{action_id}")

    def action_audit(self, action_id: str) -> dict[str, Any]:
        return self.get(f"/api/actions/{action_id}/audit")

    def approve_action(self, action_id: str, reason: str = "") -> dict[str, Any]:
        return self.post(f"/api/actions/{action_id}/approve", json={"reason": reason})

    def reject_action(self, action_id: str, reason: str = "") -> dict[str, Any]:
        return self.post(f"/api/actions/{action_id}/reject", json={"reason": reason})

    def execute_action(self, action_id: str) -> dict[str, Any]:
        return self.post(f"/api/actions/{action_id}/execute", json={})

    def verify_action(self, action_id: str, tolerance: float = 0.25,
                      wait_seconds: int = 45) -> dict[str, Any]:
        # The verification waits for the component to come back, so the
        # request needs longer than the default timeout.
        return self.post(
            f"/api/actions/{action_id}/verify",
            json={"tolerance": tolerance, "wait_seconds": wait_seconds},
            timeout=wait_seconds + 30,
        )

    def verify_incident(self, incident_id: str, tolerance: float = 0.25,
                        wait_seconds: int = 45) -> dict[str, Any]:
        return self.post(
            f"/api/incidents/{incident_id}/verify",
            json={"tolerance": tolerance, "wait_seconds": wait_seconds},
            timeout=wait_seconds + 30,
        )
