"""Action approval, execution and verification.

The HTTP surface for the guarded-remediation path. The separation is
deliberate and mirrors the three components:

    POST /api/actions/{id}/approve   the policy engine's human gate
    POST /api/actions/{id}/execute   the executor, at most once
    POST /api/actions/{id}/verify    the independent check

Every state change is appended to `audit_log`. The audit trail is
append-only: nothing in this codebase updates or deletes an audit row.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, policy
from ..executor import ExecutionRefused, Executor, audit
from ..verify import apply_verification, verify_incident
from .deps import require_auth

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/actions", tags=["actions"])


class ApprovalRequest(BaseModel):
    reason: str = ""
    operator: str | None = None


class RejectionRequest(BaseModel):
    reason: str = ""
    operator: str | None = None


class ExecutionRequest(BaseModel):
    operator: str | None = None


class VerificationRequest(BaseModel):
    tolerance: float = 0.25
    wait_seconds: int = 45


def _action_row(action_id: str) -> dict | None:
    with db.connection() as conn:
        row = db.fetch_one(
            conn,
            """
            SELECT action_id, incident_id, action_name, parameters, status,
                   proposed_by, approved_by, approved_at, executed_at, verified_at,
                   verification, created_at
              FROM actions WHERE action_id = %s
            """,
            (action_id,),
        )
    return dict(row) if row else None


def _with_parsed(row: dict | None) -> dict | None:
    if row is None:
        return None
    parameters = row.get("parameters")
    if isinstance(parameters, str):
        try:
            row["parameters"] = json.loads(parameters)
        except json.JSONDecodeError:
            row["parameters"] = {}
    return row


def _actor(session: dict, requested: str | None) -> str:
    return requested or session.get("email") or session.get("name") or "unknown"


# ---------------------------------------------------------------------------
# Listing and inspection
# ---------------------------------------------------------------------------

@router.get("")
def list_actions(
    incident_id: str | None = None,
    status: str | None = None,
    session: dict = Depends(require_auth),
) -> dict[str, Any]:
    clauses, params = [], []
    if incident_id:
        clauses.append("incident_id = %s")
        params.append(incident_id)
    if status:
        clauses.append("status = %s")
        params.append(status)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            f"SELECT action_id, incident_id, action_name, parameters, status, "
            f"proposed_by, approved_by, approved_at, executed_at, verified_at, created_at "
            f"FROM actions {where} ORDER BY created_at DESC LIMIT 200",
            params,
        )
    return {"success": True, "count": len(rows), "data": [_with_parsed(dict(r)) for r in rows]}


@router.get("/{action_id}")
def show_action(action_id: str, session: dict = Depends(require_auth)) -> dict[str, Any]:
    action = _with_parsed(_action_row(action_id))
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    return {"success": True, "data": action}


@router.get("/{action_id}/audit")
def action_audit(action_id: str, session: dict = Depends(require_auth)) -> dict[str, Any]:
    """The audit trail for one action."""
    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT actor, action, detail, created_at FROM audit_log "
            "WHERE target = %s ORDER BY created_at ASC, id ASC",
            (action_id,),
        )
    entries = []
    for row in rows:
        entry = dict(row)
        detail = entry.get("detail")
        if isinstance(detail, str):
            try:
                entry["detail"] = json.loads(detail)
            except json.JSONDecodeError:
                pass
        entries.append(entry)
    return {"success": True, "count": len(entries), "data": entries}


# ---------------------------------------------------------------------------
# Approval
# ---------------------------------------------------------------------------

@router.post("/{action_id}/approve")
def approve_action(
    action_id: str,
    payload: ApprovalRequest,
    session: dict = Depends(require_auth),
) -> dict[str, Any]:
    """Approve a proposed action."""
    action = _with_parsed(_action_row(action_id))
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")

    operator = _actor(session, payload.operator)
    role = session.get("role", "VIEWER")

    if action["status"] not in ("PROPOSED", "PENDING_APPROVAL"):
        raise HTTPException(
            status_code=409,
            detail=f"The action is '{action['status']}' and cannot be approved",
        )

    service = (action.get("parameters") or {}).get("service")
    container = None
    if service:
        with db.connection() as conn:
            row = db.fetch_one(conn, "SELECT container FROM services WHERE id = %s", (service,))
        container = row["container"] if row else None

    decision = policy.check(
        action_name=action["action_name"],
        parameters=action.get("parameters") or {},
        service=service,
        container=container,
        operator_role=role,
    )
    audit(operator, "ACTION_APPROVAL_REQUESTED", action_id, decision.as_dict())

    if not decision.allowed:
        audit(operator, "ACTION_APPROVAL_REFUSED", action_id, {"reason": decision.reason})
        raise HTTPException(status_code=403, detail=decision.reason)

    with db.transaction() as conn:
        db.execute(
            conn,
            "UPDATE actions SET status = 'APPROVED', approved_by = %s, approved_at = now() "
            "WHERE action_id = %s",
            (operator, action_id),
        )
        db.execute(
            conn,
            "INSERT INTO approvals (action_id, operator, decision, reason) "
            "VALUES (%s, %s, 'APPROVED', %s)",
            (action_id, operator, payload.reason or decision.reason),
        )
        db.execute(
            conn,
            "UPDATE incidents SET status = 'AWAITING_APPROVAL', updated_at = now() "
            "WHERE id = %s AND status NOT IN ('RESOLVED','CLOSED')",
            (action["incident_id"],),
        )
        db.execute(
            conn,
            "INSERT INTO incident_timeline (incident_id, event, detail) VALUES (%s, %s, %s)",
            (action["incident_id"], "ACTION_APPROVED",
             f"{operator} approved {action['action_name']}: {payload.reason or decision.reason}"),
        )

    audit(operator, "ACTION_APPROVED", action_id, {"reason": payload.reason})
    return {"success": True, "data": _with_parsed(_action_row(action_id))}


@router.post("/{action_id}/reject")
def reject_action(
    action_id: str,
    payload: RejectionRequest,
    session: dict = Depends(require_auth),
) -> dict[str, Any]:
    """Reject a proposed action."""
    action = _with_parsed(_action_row(action_id))
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    if action["status"] not in ("PROPOSED", "PENDING_APPROVAL"):
        raise HTTPException(
            status_code=409,
            detail=f"The action is '{action['status']}' and cannot be rejected",
        )

    operator = _actor(session, payload.operator)

    with db.transaction() as conn:
        db.execute(
            conn,
            "UPDATE actions SET status = 'REJECTED' WHERE action_id = %s",
            (action_id,),
        )
        db.execute(
            conn,
            "INSERT INTO approvals (action_id, operator, decision, reason) "
            "VALUES (%s, %s, 'REJECTED', %s)",
            (action_id, operator, payload.reason),
        )
        db.execute(
            conn,
            "INSERT INTO incident_timeline (incident_id, event, detail) VALUES (%s, %s, %s)",
            (action["incident_id"], "ACTION_REJECTED",
             f"{operator} rejected {action['action_name']}: {payload.reason}"),
        )

    audit(operator, "ACTION_REJECTED", action_id, {"reason": payload.reason})
    return {"success": True, "data": _with_parsed(_action_row(action_id))}


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

@router.post("/{action_id}/execute")
def execute_action(
    action_id: str,
    payload: ExecutionRequest,
    session: dict = Depends(require_auth),
) -> dict[str, Any]:
    """Execute an approved action — at most once."""
    operator = _actor(session, payload.operator)
    role = session.get("role", "VIEWER")

    executor = Executor()
    try:
        result = executor.execute(action_id, operator, role)
    except ExecutionRefused as exc:
        raise HTTPException(status_code=409, detail=exc.reason) from exc

    return {"success": True, "data": result}


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

@router.post("/{action_id}/verify")
def verify_action(
    action_id: str,
    payload: VerificationRequest,
    session: dict = Depends(require_auth),
) -> dict[str, Any]:
    """Verify, independently, that the remediation worked."""
    action = _with_parsed(_action_row(action_id))
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")

    verification = verify_incident(
        action["incident_id"],
        tolerance=payload.tolerance,
        wait_seconds=payload.wait_seconds,
    )
    apply_verification(action["incident_id"], verification, action_id=action_id)

    return {"success": True, "data": verification.as_dict()}
