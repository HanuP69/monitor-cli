"""Request dependencies.

Session extraction reproduces `backend/gateway/routes/auth.js:7-19` exactly:
cookie first, then `Authorization: Bearer`, then `X-Session-Id`.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request

from .. import bus
from ..config import get_settings

SESSION_COOKIE = "nexus_session"


def extract_session_id(request: Request) -> str | None:
    """Find the operator's session id, in the baseline's priority order."""
    cookie = request.cookies.get(SESSION_COOKIE)
    if cookie:
        return cookie

    auth_header = request.headers.get("authorization")
    if auth_header and auth_header.startswith("Bearer "):
        return auth_header[7:]

    header = request.headers.get("x-session-id")
    if header:
        return header

    return None


def current_session(request: Request) -> dict[str, Any] | None:
    """Resolve the session, refreshing its sliding TTL."""
    session_id = extract_session_id(request)
    if not session_id:
        return None
    return bus.get_session(session_id)


def require_auth(request: Request) -> dict[str, Any]:
    """FastAPI dependency enforcing a valid operator session.

    A service token is also accepted. The monitoring daemon uses it to raise
    incidents without an operator session: it is an operator-less request
    from a trusted component of the system, not a privileged one. It carries
    OPERATOR authority and nothing more.
    """
    cfg = get_settings()
    session_id = extract_session_id(request)

    if cfg.service_token and session_id == cfg.service_token:
        session = {
            "userId": "service:monitor",
            "email": "monitor@nexus.local",
            "name": "monitor daemon",
            "role": "OPERATOR",
        }
        request.state.session = session
        return session

    if not session_id:
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: Authentication session required",
        )

    session = bus.get_session(session_id)
    if not session:
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: Session expired or invalid",
        )

    request.state.session = session
    return session
