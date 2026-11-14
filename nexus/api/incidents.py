"""The incident ledger.

Port of `backend/gateway/routes/incidents.js`, with one structural change
that ADR 0003 requires:

    POST /api/incidents now writes the incident row **and** a pending-event
    row into the outbox inside a single transaction.

In the baseline the equivalent write was missing entirely — the engine
diagnosed and nothing persisted the result, so the ledger and the engine
were disconnected systems. See `docs/claims-audit.md` §R2.

The invariant this endpoint now guarantees:

    An incident cannot exist without a job to investigate it.
    A job cannot exist without an incident.

If the transaction rolls back, neither exists. If it commits, both do.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..config import get_settings
from ..db_core.cache_aside import CacheAside
from .deps import require_auth
from .serialize import jsonify, num

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/incidents", tags=["incidents"])

EVIDENCE_BUCKETS = {"metric", "log", "dependency", "historical", "trace", "deployment", "container"}

# Cache-aside for hot incident dossiers.
_incident_cache = CacheAside(ttl=300)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class IncidentCreate(BaseModel):
    id: str
    service: str
    severity: str = "MEDIUM"
    symptoms: list[dict[str, Any]] = Field(default_factory=list)
    initialTimelineDetail: str | None = None
    summary: str | None = None
    fingerprint: str | None = None
    detectedAt: str | None = None


class StatusUpdate(BaseModel):
    status: str
    detail: str | None = None


class TimelineEvent(BaseModel):
    event: str
    detail: str = ""


class EvidenceAdd(BaseModel):
    bucket: str
    evidence: dict[str, Any] | list[dict[str, Any]]


class DiagnosisWrite(BaseModel):
    rootCause: str | None = None
    confidence: float | None = None
    candidates: dict[str, float] = Field(default_factory=dict)
    method: str = "graph_bayesian_topological_inversion"
    explanation: str | None = None
    abstained: bool = False
    abstainReason: str | None = None
    margin: float | None = None
    hypothesisSpace: list[str] = Field(default_factory=list)
    priors: dict[str, float] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Serialisation
# ---------------------------------------------------------------------------

def _num(value) -> float | None:
    """PostgreSQL NUMERIC arrives as `Decimal`. The API speaks floats."""
    if value is None:
        return None
    return float(value)

def _incident_payload(conn, row) -> dict[str, Any]:
    """Assemble the full dossier for one incident."""
    incident = dict(row)
    incident_id = incident["id"]

    timeline = db.fetch_all(
        conn,
        "SELECT at, event, detail FROM incident_timeline "
        "WHERE incident_id = %s ORDER BY at ASC, id ASC",
        (incident_id,),
    )

    evidence_rows = db.fetch_all(
        conn,
        "SELECT kind, source, observed_at, observed_value, baseline_value, unit, payload, "
        "       consumed_by, log_likelihood, likelihood_ratio, note "
        "FROM evidence WHERE incident_id = %s ORDER BY id ASC",
        (incident_id,),
    )
    buckets: dict[str, list[dict[str, Any]]] = {b: [] for b in EVIDENCE_BUCKETS}
    for row_ in evidence_rows:
        item = dict(row_)
        payload = item.get("payload") or {}
        item["observed_value"] = _num(item.get("observed_value"))
        item["baseline_value"] = _num(item.get("baseline_value"))
        item["log_likelihood"] = _num(item.get("log_likelihood"))
        item["likelihood_ratio"] = _num(item.get("likelihood_ratio"))
        buckets.setdefault(item["kind"], []).append({**payload, "provenance": item})

    diagnosis_rows = db.fetch_all(
        conn,
        "SELECT engine_version, method, root_cause, abstained, abstain_reason, confidence, "
        "       margin, hypothesis_space, priors, candidates, calibration, explanation, created_at "
        "FROM diagnoses WHERE incident_id = %s ORDER BY created_at DESC, id DESC",
        (incident_id,),
    )
    for d in diagnosis_rows:
        d["confidence"] = _num(d["confidence"])
        d["margin"] = _num(d["margin"])

    actions = db.fetch_all(
        conn,
        "SELECT action_id, action_name, parameters, status, proposed_by, approved_by, "
        "       approved_at, executed_at, verified_at, verification, created_at "
        "FROM actions WHERE incident_id = %s ORDER BY created_at DESC",
        (incident_id,),
    )

    incident["timeline"] = [dict(t) for t in timeline]
    incident["evidence"] = {k: v for k, v in buckets.items() if v}
    incident["diagnoses"] = [dict(d) for d in diagnosis_rows]
    incident["actions"] = [dict(a) for a in actions]

    latest = incident["diagnoses"][0] if incident["diagnoses"] else None
    if latest:
        incident["diagnosis"] = {
            "rootCause": latest["root_cause"],
            "confidence": latest["confidence"],
            "candidates": latest["candidates"],
            "method": latest["method"],
            "explanation": latest["explanation"],
            "abstained": latest["abstained"],
            "abstainReason": latest["abstain_reason"],
            "margin": latest["margin"],
        }
    return incident


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.get("")
def list_incidents(
    status: str | None = None,
    severity: str | None = None,
    service: str | None = None,
    limit: int = 50,
    session: dict = Depends(require_auth),
) -> dict[str, Any]:
    clauses, params = [], []
    if status:
        clauses.append("status = %s")
        params.append(status)
    if severity:
        clauses.append("severity = %s")
        params.append(severity)
    if service:
        clauses.append("service = %s")
        params.append(service)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)

    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            f"SELECT id, fingerprint, service, severity, status, detected_at, resolved_at, "
            "       remediation_state, "
            f"summary, lease_owner, lease_epoch, created_at, updated_at "
            f"FROM incidents {where} ORDER BY detected_at DESC LIMIT %s",
            params,
        )
    return {"success": True, "count": len(rows), "data": [dict(r) for r in rows]}


@router.post("")
def create_incident(payload: IncidentCreate, session: dict = Depends(require_auth)) -> dict[str, Any]:
    """Create an incident and enqueue its investigation — atomically."""
    if not payload.id or not payload.service:
        raise HTTPException(status_code=400, detail="id and service are required")

    cfg = get_settings()
    detail = payload.initialTimelineDetail or f"Incident detected on {payload.service}"

    event_id = str(payload.id)

    try:
        with db.transaction() as conn:
            row = db.fetch_one(
                conn,
                """
                INSERT INTO incidents
                    (id, fingerprint, service, severity, status, summary, detected_at)
                VALUES (%s, %s, %s, %s, 'DETECTED', %s, COALESCE(%s::timestamptz, now()))
                RETURNING id, fingerprint, service, severity, status, detected_at,
                          resolved_at, summary, created_at, updated_at
                """,
                (
                    payload.id,
                    payload.fingerprint,
                    payload.service,
                    payload.severity,
                    payload.summary,
                    payload.detectedAt,
                ),
            )

            db.execute(
                conn,
                """
                INSERT INTO incident_timeline (incident_id, event, detail)
                VALUES (%s, 'INCIDENT_CREATED', %s)
                """,
                (payload.id, detail),
            )

            for symptom in payload.symptoms:
                kind = symptom.get("kind") or "metric"
                if kind not in EVIDENCE_BUCKETS:
                    kind = "metric"
                db.execute(
                    conn,
                    """
                    INSERT INTO evidence
                        (incident_id, kind, source, observed_at, observed_value,
                         baseline_value, payload)
                    VALUES (%s, %s, %s, now(), %s, %s, %s)
                    """,
                    (
                        payload.id,
                        kind,
                        # The `symptom:` prefix distinguishes the symptoms that
                        # were recorded when the incident was raised from the
                        # evidence an investigation gathers later. Without it
                        # the investigator reads its own output back as input.
                        "symptom:" + str(
                            symptom.get("service") or symptom.get("target") or payload.service
                        ),
                        symptom.get("value"),
                        symptom.get("baseline"),
                        json.dumps(symptom, default=str),
                    ),
                )

            # ADR 0003: the pending event is committed with the incident.
            db.execute(
                conn,
                """
                INSERT INTO outbox (aggregate_type, aggregate_id, topic, payload)
                VALUES ('incident', %s, %s, %s)
                """,
                (
                    payload.id,
                    cfg.job_stream,
                    json.dumps(
                        {
                            "event_id": event_id,
                            "incident_id": payload.id,
                            "service": payload.service,
                            "severity": payload.severity,
                            "detected_at": str(row["detected_at"]),
                        },
                        default=str,
                    ),
                ),
            )
    except Exception as exc:
        # A duplicate incident id and a duplicate open condition are both
        # conflicts the caller can act on, not server faults.
        if "incidents_one_open_per_fingerprint" in str(exc):
            raise HTTPException(
                status_code=409,
                detail="An open incident already exists for this condition",
            ) from exc
        if "incidents_pkey" in str(exc):
            raise HTTPException(
                status_code=409,
                detail=f"An incident with the id '{payload.id}' already exists",
            ) from exc
        raise

    return {"success": True, "data": dict(row)}


@router.get("/{incident_id}")
def get_incident(incident_id: str, session: dict = Depends(require_auth)) -> dict[str, Any]:
    cache_key = f"incident:{incident_id}"
    cached = _incident_cache.get(cache_key)
    if cached is not None:
        return cached

    with db.connection() as conn:
        row = db.fetch_one(
            conn,
            "SELECT id, fingerprint, service, severity, status, detected_at, resolved_at, "
            "       remediation_state, "
            "summary, lease_owner, lease_epoch, created_at, updated_at "
            "FROM incidents WHERE id = %s",
            (incident_id,),
        )
        if not row:
            raise HTTPException(status_code=404, detail="Incident not found")
        payload = _incident_payload(conn, row)
    result = {"success": True, "data": payload}
    _incident_cache.put(cache_key, result)
    return result


@router.patch("/{incident_id}/status")
def update_status(
    incident_id: str, payload: StatusUpdate, session: dict = Depends(require_auth)
) -> dict[str, Any]:
    _incident_cache.delete(f"incident:{incident_id}")
    with db.transaction() as conn:
        row = db.fetch_one(
            conn,
            """
            UPDATE incidents
               SET status = %s,
                   resolved_at = CASE WHEN %s = 'RESOLVED' THEN now() ELSE resolved_at END,
                   updated_at = now()
             WHERE id = %s
            RETURNING id, fingerprint, service, severity, status, detected_at, resolved_at,
                      summary, created_at, updated_at
            """,
            (payload.status, payload.status, incident_id),
        )
        if not row:
            raise HTTPException(status_code=404, detail="Incident not found")

        db.execute(
            conn,
            """
            INSERT INTO incident_timeline (incident_id, event, detail)
            VALUES (%s, %s, %s)
            """,
            (incident_id, f"STATUS_{payload.status}", payload.detail or
             f"Status transitioned to {payload.status}"),
        )
    return {"success": True, "data": dict(row)}


@router.post("/{incident_id}/timeline")
def add_timeline(
    incident_id: str, payload: TimelineEvent, session: dict = Depends(require_auth)
) -> dict[str, Any]:
    if not payload.event:
        raise HTTPException(status_code=400, detail="event is required")

    _incident_cache.delete(f"incident:{incident_id}")
    with db.transaction() as conn:
        exists = db.fetch_one(conn, "SELECT 1 AS ok FROM incidents WHERE id = %s", (incident_id,))
        if not exists:
            raise HTTPException(status_code=404, detail="Incident not found")

        db.execute(
            conn,
            "INSERT INTO incident_timeline (incident_id, event, detail) VALUES (%s, %s, %s)",
            (incident_id, payload.event, payload.detail),
        )
    return {"success": True, "data": {"incidentId": incident_id, "event": payload.event}}


@router.post("/{incident_id}/evidence")
def add_evidence(
    incident_id: str, payload: EvidenceAdd, session: dict = Depends(require_auth)
) -> dict[str, Any]:
    if payload.bucket not in EVIDENCE_BUCKETS:
        raise HTTPException(
            status_code=400,
            detail=f"bucket must be one of {sorted(EVIDENCE_BUCKETS)}",
        )

    items = payload.evidence if isinstance(payload.evidence, list) else [payload.evidence]

    _incident_cache.delete(f"incident:{incident_id}")
    with db.transaction() as conn:
        exists = db.fetch_one(conn, "SELECT 1 AS ok FROM incidents WHERE id = %s", (incident_id,))
        if not exists:
            raise HTTPException(status_code=404, detail="Incident not found")

        for item in items:
            db.execute(
                conn,
                """
                INSERT INTO evidence
                    (incident_id, kind, source, observed_at, observed_value,
                     baseline_value, unit, payload)
                VALUES (%s, %s, %s, COALESCE(%s::timestamptz, now()), %s, %s, %s, %s)
                """,
                (
                    incident_id,
                    payload.bucket,
                    str(item.get("source") or "unknown"),
                    item.get("observedAt"),
                    item.get("value"),
                    item.get("baseline"),
                    item.get("unit"),
                    json.dumps(item, default=str),
                ),
            )

        db.execute(
            conn,
            "UPDATE incidents SET status = 'INVESTIGATING', updated_at = now() WHERE id = %s",
            (incident_id,),
        )
    return {"success": True, "count": len(items)}


class VerificationRequest(BaseModel):
    tolerance: float = 0.25
    wait_seconds: int = 45


@router.post("/{incident_id}/verify")
def verify_incident_endpoint(
    incident_id: str,
    payload: VerificationRequest,
    session: dict = Depends(require_auth),
) -> dict[str, Any]:
    """Verify, independently, that an incident has recovered.

    The verifier reads the affected component **directly** — its health and
    metrics endpoints — rather than trusting the evidence the investigation
    gathered. The incident is resolved only if the breaching metrics are
    back within tolerance of their baselines.
    """
    from ..verify import apply_verification, verify_incident as run_verification

    verification = run_verification(
        incident_id, tolerance=payload.tolerance, wait_seconds=payload.wait_seconds
    )
    apply_verification(incident_id, verification)
    return {"success": True, "data": verification.as_dict()}


@router.post("/{incident_id}/diagnosis")
def write_diagnosis(
    incident_id: str, payload: DiagnosisWrite, session: dict = Depends(require_auth)
) -> dict[str, Any]:
    """Persist a diagnosis and move the incident to DIAGNOSED.

    This is the endpoint the baseline never called. It exists now because the
    engine writes to the same database the CLI reads.
    """
    _incident_cache.delete(f"incident:{incident_id}")
    with db.transaction() as conn:
        exists = db.fetch_one(conn, "SELECT 1 AS ok FROM incidents WHERE id = %s", (incident_id,))
        if not exists:
            raise HTTPException(status_code=404, detail="Incident not found")

        db.execute(
            conn,
            """
            INSERT INTO diagnoses
                (incident_id, engine_version, method, root_cause, abstained, abstain_reason,
                 confidence, margin, hypothesis_space, priors, candidates, explanation)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                incident_id,
                "0.2.0",
                payload.method,
                payload.rootCause,
                payload.abstained,
                payload.abstainReason,
                payload.confidence,
                payload.margin,
                json.dumps(payload.hypothesisSpace),
                json.dumps(payload.priors),
                json.dumps(payload.candidates),
                payload.explanation,
            ),
        )

        db.execute(
            conn,
            """
            INSERT INTO incident_timeline (incident_id, event, detail)
            VALUES (%s, 'DIAGNOSIS_COMPLETED', %s)
            """,
            (
                incident_id,
                f"Root cause identified as {payload.rootCause} with "
                f"{round((payload.confidence or 0) * 100)}% confidence",
            ),
        )

        db.execute(
            conn,
            "UPDATE incidents SET status = 'DIAGNOSED', updated_at = now() WHERE id = %s",
            (incident_id,),
        )

    return {"success": True, "data": {"incidentId": incident_id, "diagnosis": payload.model_dump()}}
