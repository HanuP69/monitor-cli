"""The outbox relay and the investigation worker.

These are the tests that prove the event path actually works end to end:
an incident becomes a job, the job becomes an investigation, and the
investigation becomes a persisted diagnosis — exactly once, even when the
same event is delivered more than once.

They require the live stack (PostgreSQL, Redis and the API), so they skip
themselves, loudly, when it is not running.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _stack_available() -> tuple[bool, str]:
    try:
        import httpx

        response = httpx.get("http://127.0.0.1:8000/api/health", timeout=5)
        if response.status_code != 200:
            return False, f"the API returned {response.status_code}"
        return True, ""
    except Exception as exc:
        return False, f"the NEXUS API is not reachable ({exc}) — run 'nexus up'"


AVAILABLE, REASON = _stack_available()

pytestmark = pytest.mark.skipif(not AVAILABLE, reason=REASON)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def client():
    """An API client with its own operator session.

    The suite must not depend on whoever happens to be logged in on this
    machine, so it registers its own operator and authenticates with it.
    """
    from nexus.cli.client import NexusClient

    with NexusClient(use_local_session=False) as anonymous:
        email = f"pipeline-{uuid.uuid4().hex[:10]}@nexus.io"
        anonymous.register(email, "pipeline-test-password", "Pipeline Test", "ADMIN")
        session = anonymous.login(email, "pipeline-test-password")["sessionId"]

    with NexusClient(session_id=session) as c:
        yield c


def _new_incident(client, service: str = "payment-service") -> str:
    incident_id = f"INC-T3-{uuid.uuid4().hex[:8]}"
    client.create_incident(
        id=incident_id,
        service=service,
        severity="HIGH",
        symptoms=[
            {"service": "redis", "metric": "redis_latency_ms", "value": 1620,
             "baseline": 8.5, "zScore": 18.2},
            {"service": "payment-service", "metric": "payment_latency_ms", "value": 2850,
             "baseline": 95.0, "zScore": 12.4},
        ],
        initialTimelineDetail="phase 3 test",
        fingerprint=f"fp-{uuid.uuid4().hex}",
    )
    return incident_id


def _outbox_row(incident_id: str):
    from nexus import db

    with db.connection() as conn:
        return db.fetch_one(
            conn,
            "SELECT id, aggregate_id, topic, published_at, attempts FROM outbox "
            "WHERE aggregate_id = %s",
            (incident_id,),
        )


def _diagnoses(incident_id: str) -> list:
    from nexus import db

    with db.connection() as conn:
        return db.fetch_all(
            conn,
            "SELECT root_cause, confidence, abstained, abstain_reason, candidates "
            "FROM diagnoses WHERE incident_id = %s ORDER BY id",
            (incident_id,),
        )


def _incident_status(incident_id: str) -> str:
    from nexus import db

    with db.connection() as conn:
        row = db.fetch_one(conn, "SELECT status FROM incidents WHERE id = %s", (incident_id,))
    return row["status"] if row else "MISSING"


def _drain(worker, limit: int = 20) -> list:
    """Read whatever is pending for this worker."""
    from nexus import bus

    messages = []
    for _ in range(limit):
        batch = bus.read_new(
            worker.stream, worker.group, worker.name,
            count=10, block_ms=200, settings=worker.settings,
        )
        if not batch:
            break
        messages.extend(batch)
    return messages


def _run_pipeline(worker, incident_id: str, timeout: float = 30.0) -> bool:
    """Relay, then process, until the incident is diagnosed."""
    from nexus.relay import OutboxRelay

    relay = OutboxRelay()
    deadline = time.time() + timeout

    while time.time() < deadline:
        relay.publish_batch()
        for message_id, fields in _drain(worker):
            worker.process(message_id, fields)
        if _diagnoses(incident_id):
            return True
        time.sleep(0.3)
    return False


@pytest.fixture(scope="module")
def worker():
    """A worker and a relay driven by the test.

    The stack runs its own worker *and* its own relay, and both would race
    with the test for every incident: the background relay could publish
    the event before the test's relay looked at it, and the background
    worker could investigate the incident before the test asked for it.
    Both are therefore stopped for the duration of this module and
    restarted afterwards.

    Without that isolation, the tests would be asserting on whatever
    happened to win the race, which is worse than not testing at all.
    """
    import subprocess

    from nexus.worker import InvestigationWorker

    def _compose(*args):
        return subprocess.run(
            ["docker", "compose", "-f", str(REPO_ROOT / "docker-compose.yml"), *args],
            cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=60,
        )

    stopped = []
    for service in ("worker", "relay"):
        if _compose("stop", service).returncode == 0:
            stopped.append(service)

    instance = InvestigationWorker(name="test-worker")
    instance.ensure_group()

    yield instance

    for service in stopped:
        _compose("start", service)


# --------------------------------------------------------------------------
# The outbox
# --------------------------------------------------------------------------

def test_creating_an_incident_writes_an_outbox_row(client):
    """The write side of the guarantee: the pending event exists.

    Whether it has already been published is a race with the running
    relay, so it is not asserted here; the relay's own behaviour is
    asserted separately.
    """
    incident_id = _new_incident(client)
    row = _outbox_row(incident_id)

    assert row is not None, "no outbox row was written"
    assert row["aggregate_id"] == incident_id
    assert row["topic"], "the outbox row has no topic"


def test_the_relay_publishes_the_event_and_marks_it_published(client):
    from nexus.relay import OutboxRelay

    incident_id = _new_incident(client)
    relay = OutboxRelay()
    published = relay.publish_batch()

    assert published >= 1, "the relay published nothing"
    row = _outbox_row(incident_id)
    assert row["published_at"] is not None, "the outbox row was not marked published"


def test_the_relay_does_not_publish_the_same_event_twice(client):
    """The relay is idempotent: a published row is not published again."""
    from nexus.relay import OutboxRelay

    incident_id = _new_incident(client)
    relay = OutboxRelay()

    relay.publish_batch()
    first = _outbox_row(incident_id)["published_at"]

    relay.publish_batch()
    relay.publish_batch()
    second = _outbox_row(incident_id)["published_at"]

    assert first == second, "the relay republished an already-published event"


def test_the_published_message_carries_the_outbox_id(client):
    """The message id must be the outbox id, because that is the worker's
    deduplication key."""
    from nexus import bus, db

    incident_id = _new_incident(client)
    row = _outbox_row(incident_id)

    with db.connection() as conn:
        # Find the message for this outbox row in the stream.
        stream = db.fetch_one(
            conn,
            "SELECT topic FROM outbox WHERE aggregate_id = %s",
            (incident_id,),
        )

    from nexus.relay import OutboxRelay

    OutboxRelay().publish_batch()

    client_ = bus.get_client()
    entries = client_.xrange(stream["topic"])
    matching = [
        fields for _message_id, fields in entries
        if fields.get("id") == str(row["id"])
    ]

    assert matching, "the published message does not carry the outbox id"
    assert matching[0]["incident_id"] == incident_id


# --------------------------------------------------------------------------
# The worker
# --------------------------------------------------------------------------

def test_the_incident_ends_up_diagnosed(client, worker):
    """The whole path: create -> outbox -> stream -> worker -> diagnosis."""
    incident_id = _new_incident(client)

    assert _run_pipeline(worker, incident_id), "the incident was never diagnosed"

    diagnosis = _diagnoses(incident_id)[-1]
    assert diagnosis["root_cause"] is not None, (
        f"the worker abstained: {diagnosis['abstain_reason']}"
    )
    assert diagnosis["confidence"] is not None

    # The incident ends up either diagnosed, or awaiting approval because
    # the workflow proposed a consequential action. Both are terminal
    # states of the investigation; ESCALATED would mean it abstained.
    assert _incident_status(incident_id) in {"DIAGNOSED", "AWAITING_APPROVAL"}


def test_the_diagnosis_attributes_the_cause_to_the_dependency(client, worker):
    """A Redis latency symptom must be attributed to redis.

    This is the symptom-versus-cause distinction in its simplest form: the
    symptom is reported on payment-service, but the cause is the
    dependency it is waiting on.
    """
    incident_id = _new_incident(client)
    assert _run_pipeline(worker, incident_id)

    diagnosis = _diagnoses(incident_id)[-1]
    assert diagnosis["root_cause"] == "redis", (
        f"expected redis, got {diagnosis['root_cause']} "
        f"with candidates {diagnosis['candidates']}"
    )


def test_the_candidate_set_comes_from_the_service_registry(client, worker):
    """The topology is the source of truth, so the hypothesis space is the
    registry's graph — not a file that could drift from it."""
    incident_id = _new_incident(client)
    assert _run_pipeline(worker, incident_id)

    candidates = _diagnoses(incident_id)[-1]["candidates"]
    if isinstance(candidates, str):
        candidates = json.loads(candidates)
    assert "redis" in candidates
    assert "postgres" in candidates, (
        f"the hypothesis space is {sorted(candidates)}; it should include the "
        "services payment-service depends on"
    )


def test_processing_the_same_event_twice_does_not_duplicate_the_diagnosis(client, worker):
    """Idempotency.

    The same message must not produce two diagnoses. This is what makes
    at-least-once delivery safe.
    """
    from nexus.relay import OutboxRelay

    incident_id = _new_incident(client)
    OutboxRelay().publish_batch()

    message = None
    deadline = time.time() + 15
    while time.time() < deadline and message is None:
        batch = _drain(worker)
        for message_id, fields in batch:
            if fields.get("incident_id") == incident_id:
                message = (message_id, fields)
                break
        time.sleep(0.2)

    if message is None:
        pytest.skip("no message for this incident was available to replay")

    message_id, fields = message
    worker.process(message_id, fields)
    first_count = len(_diagnoses(incident_id))

    worker.process(message_id, fields)
    second_count = len(_diagnoses(incident_id))

    assert second_count == first_count, (
        f"the diagnosis was written {second_count - first_count} extra time(s)"
    )


def test_the_worker_records_the_event_as_processed(client, worker):
    """The idempotency marker is what makes the replay safe."""
    from nexus import db

    incident_id = _new_incident(client)
    assert _run_pipeline(worker, incident_id)

    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT event_id, worker FROM processed_events WHERE incident_id = %s",
            (incident_id,),
        )

    assert rows, "the event was not recorded as processed"
    assert len(rows) == 1, "the event was recorded more than once"


def test_the_lease_prevents_a_second_worker_from_investigating(client):
    """Two workers must not investigate the same incident concurrently."""
    from nexus import db
    from nexus.worker import InvestigationWorker

    incident_id = _new_incident(client)

    with db.transaction() as conn:
        epoch = db.fetch_one(
            conn,
            """
            UPDATE incidents
               SET lease_owner = 'holder', lease_expires_at = now() + interval '60 seconds',
                   lease_epoch = lease_epoch + 1
             WHERE id = %s AND (lease_expires_at IS NULL OR lease_expires_at < now())
            RETURNING lease_epoch
            """,
            (incident_id,),
        )
    assert epoch is not None, "the lease could not be taken"

    worker = InvestigationWorker(name="second-worker")
    with db.transaction() as conn:
        taken = worker.acquire_lease(conn, incident_id)
    assert taken is None, "a second worker took a lease that was already held"


def test_a_stale_worker_cannot_overwrite_a_newer_result(client):
    """The fencing token.

    A worker that was slow enough to lose its lease must not be able to
    write its stale result over the result of the worker that took over.
    """
    from nexus import db

    incident_id = _new_incident(client)

    with db.transaction() as conn:
        first_epoch = db.fetch_one(
            conn,
            """
            UPDATE incidents
               SET lease_owner = 'stale', lease_expires_at = now() + interval '60 seconds',
                   lease_epoch = lease_epoch + 1
             WHERE id = %s
            RETURNING lease_epoch
            """,
            (incident_id,),
        )["lease_epoch"]

        second_epoch = db.fetch_one(
            conn,
            """
            UPDATE incidents
               SET lease_owner = 'fresh', lease_expires_at = now() + interval '60 seconds',
                   lease_epoch = lease_epoch + 1
             WHERE id = %s
            RETURNING lease_epoch
            """,
            (incident_id,),
        )["lease_epoch"]

    assert second_epoch > first_epoch

    with db.transaction() as conn:
        updated = db.execute(
            conn,
            "UPDATE incidents SET status = 'DIAGNOSED' WHERE id = %s AND lease_epoch = %s",
            (incident_id, first_epoch),
        )

    assert updated == 0, "a stale worker overwrote the newer result"


# --------------------------------------------------------------------------
# The investigation
# --------------------------------------------------------------------------

def test_the_investigation_does_not_duplicate_evidence(client, worker):
    """The investigation must not read back its own output.

    The symptoms and the investigation's evidence live in the same table.
    If the investigator collected every row, it would re-write the
    symptoms it read, and the table would grow on every pass.
    """
    from nexus import db

    incident_id = _new_incident(client)
    assert _run_pipeline(worker, incident_id)

    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT source, count(*) AS n FROM evidence WHERE incident_id = %s GROUP BY source",
            (incident_id,),
        )
        trace_count = db.fetch_one(
            conn,
            "SELECT count(*) AS n FROM evidence WHERE incident_id = %s AND kind = 'trace'",
            (incident_id,),
        )["n"]

    assert rows

    # The symptoms must appear exactly once each. If the investigator
    # collected every row in the table it would re-write the symptoms it
    # read, and the table would grow on every pass.
    symptom_rows = [r for r in rows if r["source"].startswith("symptom:")]
    assert symptom_rows, "the incident's symptoms are missing"
    for row in symptom_rows:
        assert row["n"] == 1, f"the symptom {row['source']} was written {row['n']} times"
    assert len(symptom_rows) == 2, "the symptoms were duplicated"

    # The trace evidence is bounded: it reports the slowest requests, not
    # every request that ever happened.
    assert trace_count <= 5, f"{trace_count} trace spans were gathered; the bound is 5"


def test_the_diagnosis_has_evidence_with_provenance(client, worker):
    """Every evidence item must say where it came from."""
    from nexus import db

    incident_id = _new_incident(client)
    assert _run_pipeline(worker, incident_id)

    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT kind, source, observed_at FROM evidence WHERE incident_id = %s",
            (incident_id,),
        )

    assert rows
    for row in rows:
        assert row["kind"]
        assert row["source"], "an evidence item has no source"
        assert row["observed_at"] is not None, "an evidence item has no timestamp"


def test_the_investigation_gathers_trace_evidence(client, worker):
    """The candidate trigger requests.

    The trace evidence is what makes request-level attribution possible:
    the requests that were running through the affected component, with
    their trace ids.
    """
    import httpx

    from nexus.trace import new_traceparent

    incident_id = _new_incident(client)

    # Generate some traffic so there are spans in the window.
    traceparent = new_traceparent()
    try:
        httpx.post(
            "http://127.0.0.1:8080/orders",
            json={"amount": 100, "items": ["sku_a"]},
            headers={"traceparent": traceparent, "Content-Type": "application/json"},
            timeout=20,
        )
    except Exception:
        pytest.skip("the edge is not reachable, so no spans were produced")
    time.sleep(1.5)

    assert _run_pipeline(worker, incident_id)

    from nexus import db

    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT payload FROM evidence WHERE incident_id = %s AND kind = 'trace'",
            (incident_id,),
        )

    assert rows, "no trace evidence was gathered"
    payload = rows[0]["payload"]
    if isinstance(payload, str):
        payload = json.loads(payload)
    assert payload.get("trace_id"), "the trace evidence carries no trace id"
    assert payload.get("role") == "candidate_trigger_request"
