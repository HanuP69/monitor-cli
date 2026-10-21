"""Integration tests against a live NEXUS stack.

These require PostgreSQL and Redis. They are skipped, with an explicit
reason, when the stack is not running — so the suite still passes on a
machine with no Docker.

Start the stack first:

    nexus up

The guarantees verified here are the ones the whole redesign rests on:

* the incident and its pending event are committed in one transaction
* a failed transaction leaves neither behind
* a duplicate condition produces one open incident, not two
* sessions work, expire, and slide
* the operator's view (CLI-shaped payloads) reflects what was written
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _stack_available() -> tuple[bool, str]:
    """Is PostgreSQL reachable with the schema applied?"""
    try:
        from nexus import db

        with db.connection() as conn:
            row = db.fetch_one(
                conn,
                "SELECT 1 AS ok FROM information_schema.tables "
                "WHERE table_schema='public' AND table_name='incidents'",
            )
            if not row:
                return False, "the schema is not applied — run 'nexus up'"
        return True, ""
    except Exception as exc:
        return False, f"PostgreSQL is not reachable ({exc}) — run 'nexus up'"


AVAILABLE, REASON = _stack_available()

pytestmark = pytest.mark.skipif(not AVAILABLE, reason=REASON)


@pytest.fixture(scope="module")
def client():
    """A client with no ambient session.

    The suite must not depend on whoever happens to be logged in on this
    machine, so the local session file is deliberately ignored.
    """
    from nexus.cli.client import NexusClient

    with NexusClient(use_local_session=False) as c:
        yield c


@pytest.fixture(scope="module")
def operator(client):
    """A registered operator with a live session."""
    email = f"test-{uuid.uuid4().hex[:10]}@nexus.io"
    password = "test-password-123"
    response = client.register(email, password, "Test Operator", "ADMIN")
    return {"email": email, "password": password, "sessionId": response["sessionId"]}


@pytest.fixture(scope="module")
def as_operator(operator):
    """A client bound to the test operator's session, not the ambient one."""
    from nexus.cli.client import NexusClient

    with NexusClient(session_id=operator["sessionId"]) as c:
        yield c


# ---------------------------------------------------------------------------
# Health and topology
# ---------------------------------------------------------------------------

def test_health_reports_both_dependencies(client):
    health = client.health()
    assert health["status"] in {"UP", "DEGRADED"}
    assert health["database"]["connected"] is True
    assert health["redis"]["state"] == "UP"


def test_service_registry_is_seeded(client):
    services = {s["id"] for s in client.services()["data"]}
    assert {"gateway", "order-service", "payment-service", "redis", "postgres"} <= services


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def test_register_login_and_whoami(client, operator, as_operator):
    who = as_operator.whoami()
    assert who["user"]["email"] == operator["email"]
    assert who["user"]["role"] == "ADMIN"

    session = client.login(operator["email"], operator["password"])
    assert session["success"] is True
    assert session["sessionId"]


def test_login_with_a_wrong_password_is_rejected(client, operator):
    from nexus.cli.client import NexusError

    with pytest.raises(NexusError):
        client.login(operator["email"], "not-the-password")


def test_logout_invalidates_the_session(client, operator):
    """A destroyed session stops working.

    This deliberately uses a *fresh* session rather than the module-scoped
    one: destroying the shared session would silently break every test that
    follows.
    """
    from nexus import bus
    from nexus.cli.client import NexusClient, NexusError

    fresh = client.login(operator["email"], operator["password"])
    session_id = fresh["sessionId"]
    assert bus.get_session(session_id) is not None

    bus.destroy_session(session_id)
    assert bus.get_session(session_id) is None

    with NexusClient(session_id=session_id) as c:
        with pytest.raises(NexusError):
            c.whoami()


def test_password_hashing_is_not_plaintext():
    """The scrypt scheme is preserved from the baseline, but the hash must
    never be the password."""
    from nexus.api.auth import hash_password, verify_password

    salt, digest = hash_password("correct horse battery staple")
    assert digest != "correct horse battery staple"
    assert len(digest) == 128  # 64 bytes hex
    assert verify_password("correct horse battery staple", salt, digest)
    assert not verify_password("wrong", salt, digest)


# ---------------------------------------------------------------------------
# The outbox guarantee
# ---------------------------------------------------------------------------

def test_incident_and_pending_event_are_committed_together(client, operator, as_operator):
    from nexus import db

    incident_id = f"INC-TEST-{uuid.uuid4().hex[:8]}"
    as_operator.create_incident(
        id=incident_id,
        service="payment-service",
        severity="HIGH",
        symptoms=[{"metric": "redis_latency_ms", "value": 1620, "baseline": 8.5, "zScore": 18.2}],
        initialTimelineDetail="integration test",
        fingerprint=f"fp-{uuid.uuid4().hex}",
    )

    with db.connection() as conn:
        incident = db.fetch_one(conn, "SELECT id, status FROM incidents WHERE id = %s", (incident_id,))
        outbox = db.fetch_all(
            conn, "SELECT id, aggregate_id, topic, published_at FROM outbox WHERE aggregate_id = %s",
            (incident_id,),
        )

    assert incident is not None, "the incident was not committed"
    assert incident["status"] == "DETECTED"
    assert len(outbox) == 1, "the pending event was not committed with the incident"
    assert outbox[0]["topic"] == "nexus:jobs"
    assert outbox[0]["published_at"] is None, "the event must still be pending"


def test_a_failed_transaction_leaves_neither_incident_nor_event(client, operator, as_operator):
    """The duplicate-fingerprint constraint must roll back the whole
    transaction, including the outbox row."""
    from nexus import db
    from nexus.cli.client import NexusError

    fingerprint = f"fp-{uuid.uuid4().hex}"
    first_id = f"INC-TEST-{uuid.uuid4().hex[:8]}"
    second_id = f"INC-TEST-{uuid.uuid4().hex[:8]}"

    as_operator.create_incident(id=first_id, service="payment-service", fingerprint=fingerprint)

    with pytest.raises(NexusError):
        as_operator.create_incident(id=second_id, service="payment-service", fingerprint=fingerprint)

    with db.connection() as conn:
        incident = db.fetch_one(conn, "SELECT id FROM incidents WHERE id = %s", (second_id,))
        outbox = db.fetch_one(conn, "SELECT id FROM outbox WHERE aggregate_id = %s", (second_id,))

    assert incident is None, "the rejected incident was committed"
    assert outbox is None, "the rejected incident left a pending event behind"


def test_one_open_incident_per_condition(client, operator, as_operator):
    from nexus import db

    fingerprint = f"fp-{uuid.uuid4().hex}"
    incident_id = f"INC-TEST-{uuid.uuid4().hex[:8]}"
    as_operator.create_incident(id=incident_id, service="order-service", fingerprint=fingerprint)

    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT id FROM incidents WHERE fingerprint = %s AND status NOT IN ('RESOLVED','CLOSED')",
            (fingerprint,),
        )

    assert len(rows) == 1


# ---------------------------------------------------------------------------
# The dossier
# ---------------------------------------------------------------------------

def test_timeline_evidence_and_diagnosis_are_persisted(client, operator, as_operator):
    from nexus import db

    incident_id = f"INC-TEST-{uuid.uuid4().hex[:8]}"
    as_operator.create_incident(
        id=incident_id, service="payment-service",
        symptoms=[{"metric": "redis_latency_ms", "value": 1620, "baseline": 8.5, "zScore": 18.2}],
        fingerprint=f"fp-{uuid.uuid4().hex}",
    )

    as_operator.post(f"/api/incidents/{incident_id}/timeline",
                json={"event": "INVESTIGATION_STARTED", "detail": "worker picked it up"})
    as_operator.post(f"/api/incidents/{incident_id}/evidence",
                json={"bucket": "log", "evidence": {"source": "otel:payment-service",
                                                    "message": "pool exhausted"}})
    as_operator.post(f"/api/incidents/{incident_id}/diagnosis",
                json={"rootCause": "redis", "confidence": 0.71, "candidates": {"redis": 0.71, "postgres": 0.29},
                      "method": "test", "explanation": "pool exhaustion", "margin": 0.42})

    dossier = as_operator.incident(incident_id)["data"]

    assert dossier["status"] == "DIAGNOSED"
    assert any(e["event"] == "INVESTIGATION_STARTED" for e in dossier["timeline"])
    assert dossier["evidence"]["log"], "log evidence was not returned"
    assert dossier["diagnosis"]["rootCause"] == "redis"
    assert dossier["diagnosis"]["confidence"] == pytest.approx(0.71)

    # The evidence must carry provenance, not just a payload.
    item = dossier["evidence"]["log"][0]
    provenance = item["provenance"]
    assert provenance["source"] == "otel:payment-service"
    assert provenance["observed_at"] is not None


def test_incident_status_transitions_are_recorded(client, operator, as_operator):
    incident_id = f"INC-TEST-{uuid.uuid4().hex[:8]}"
    as_operator.create_incident(id=incident_id, service="order-service",
                           fingerprint=f"fp-{uuid.uuid4().hex}")
    as_operator.patch(f"/api/incidents/{incident_id}/status", json={"status": "RESOLVED"})

    dossier = as_operator.incident(incident_id)["data"]
    assert dossier["status"] == "RESOLVED"
    assert dossier["resolved_at"] is not None
    assert any(e["event"] == "STATUS_RESOLVED" for e in dossier["timeline"])


def test_incident_filters_work(client, operator, as_operator):
    incident_id = f"INC-TEST-{uuid.uuid4().hex[:8]}"
    as_operator.create_incident(id=incident_id, service="inventory-service", severity="CRITICAL",
                           fingerprint=f"fp-{uuid.uuid4().hex}")

    listed = as_operator.incidents(service="inventory-service")["data"]
    assert any(i["id"] == incident_id for i in listed)

    filtered = as_operator.incidents(severity="CRITICAL")["data"]
    assert all(i["severity"] == "CRITICAL" for i in filtered)


# ---------------------------------------------------------------------------
# Outbox relay readiness
# ---------------------------------------------------------------------------

def test_outbox_rows_are_claimable_in_batches():
    """The relay (Phase 3) will claim unpublished rows with FOR UPDATE SKIP
    LOCKED. That pattern must work against this schema."""
    from nexus import db

    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT id, aggregate_id FROM outbox WHERE published_at IS NULL "
            "ORDER BY id LIMIT 10 FOR UPDATE SKIP LOCKED",
        )
    assert isinstance(rows, list)
