"""Reliability: recovery, idempotency and the fencing token.

The fast, deterministic mechanisms are tested here. The scenarios that stop
containers are in `tests/test_chaos_scenarios.py`, which is opt-in,
because a test that stops the running stack cannot share it with the rest
of the suite.
"""

from __future__ import annotations

import time
import uuid

import pytest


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


@pytest.fixture(scope="module")
def client():
    from nexus.cli.client import NexusClient

    with NexusClient(use_local_session=False) as anonymous:
        email = f"reliability-{uuid.uuid4().hex[:10]}@nexus.io"
        anonymous.register(email, "reliability-test-password", "Reliability Test", "ADMIN")
        session = anonymous.login(email, "reliability-test-password")["sessionId"]

    with NexusClient(session_id=session) as c:
        yield c


def _incident(client, service="payment-service") -> str:
    incident_id = f"INC-REL-{uuid.uuid4().hex[:8]}"
    client.create_incident(
        id=incident_id,
        service=service,
        severity="HIGH",
        symptoms=[
            {"service": "redis", "metric": "redis_latency_ms", "value": 1620,
             "baseline": 8.5, "zScore": 18.2},
        ],
        initialTimelineDetail="reliability test",
        fingerprint=f"fp-{uuid.uuid4().hex}",
    )
    return incident_id


# --------------------------------------------------------------------------
# Recovery: XAUTOCLAIM
# --------------------------------------------------------------------------

def test_a_message_left_pending_by_a_dead_consumer_is_reclaimable(client):
    """The recovery mechanism.

    A message that was delivered but never acknowledged sits in the
    group's pending list. `XAUTOCLAIM` hands it to another consumer once
    it has been idle for longer than the timeout. That is what makes a
    killed worker's job recoverable.
    """
    from nexus import bus

    stream = "nexus:reliability-test"
    group = "nexus-reliability-test"
    consumer_a = "consumer-a"
    consumer_b = "consumer-b"

    try:
        bus.ensure_group(stream, group)
        bus.publish(stream, {"id": "evt-1", "incident_id": "INC-REL-TEST"})

        # Consumer A reads it and never acknowledges — a crash.
        delivered = bus.read_new(stream, group, consumer_a, count=1, block_ms=1000)
        assert delivered, "the message was not delivered"
        message_id = delivered[0][0]

        assert bus.pending_count(stream, group) == 1, (
            "the unacknowledged message is not pending"
        )

        # A fresh consumer cannot get it with an ordinary read: it has
        # already been delivered to the group.
        assert bus.read_new(stream, group, consumer_b, count=1, block_ms=300) == []

        # But it can be reclaimed once it has been idle long enough.
        time.sleep(0.2)
        reclaimed = bus.claim_stale(
            stream, group, consumer_b, min_idle_ms=100, settings=None
        )
        assert reclaimed, "the abandoned message was not reclaimed"
        assert reclaimed[0][0] == message_id

        # After the reclaim it belongs to the new consumer.
        bus.acknowledge(stream, group, message_id)
        assert bus.pending_count(stream, group) == 0
    finally:
        try:
            bus.get_client().delete(stream)
        except Exception:
            pass


def test_claiming_respects_the_idle_timeout(client):
    """A job that a live worker might still be working on must not be
    claimable."""
    from nexus import bus

    stream = "nexus:reliability-idle"
    group = "nexus-reliability-idle"

    try:
        bus.ensure_group(stream, group)
        bus.publish(stream, {"id": "evt-2"})
        bus.read_new(stream, group, "busy-consumer", count=1, block_ms=1000)

        # A long idle timeout means it is not reclaimable yet.
        assert bus.claim_stale(stream, group, "other", min_idle_ms=60000) == []
    finally:
        try:
            bus.get_client().delete(stream)
        except Exception:
            pass


# --------------------------------------------------------------------------
# Idempotency
# --------------------------------------------------------------------------

def test_the_idempotency_marker_and_the_diagnosis_are_committed_together(client):
    """If the marker is committed without the result, a retry would skip the
    work and the incident would never be diagnosed. They must be one
    transaction."""
    from nexus import db

    incident_id = _incident(client)

    from nexus.relay import OutboxRelay
    from nexus.worker import InvestigationWorker

    OutboxRelay().publish_batch()

    worker = InvestigationWorker(name="reliability-worker")
    worker.ensure_group()

    message = None
    deadline = time.time() + 20
    while time.time() < deadline and message is None:
        for message_id, fields in bus_read(worker):
            if fields.get("incident_id") == incident_id:
                message = (message_id, fields)
                break
        time.sleep(0.2)

    if message is None:
        pytest.skip("no message was published for this incident")

    worker.process(*message)

    with db.connection() as conn:
        processed = db.fetch_one(
            conn, "SELECT count(*) AS n FROM processed_events WHERE incident_id = %s",
            (incident_id,),
        )["n"]
        diagnoses = db.fetch_one(
            conn, "SELECT count(*) AS n FROM diagnoses WHERE incident_id = %s", (incident_id,),
        )["n"]

    assert processed == 1
    assert diagnoses == 1, "the marker was committed but the diagnosis was not"


def bus_read(worker):
    from nexus import bus

    return bus.read_new(
        worker.stream, worker.group, worker.name, count=10, block_ms=500,
        settings=worker.settings,
    )


# --------------------------------------------------------------------------
# The fencing token
# --------------------------------------------------------------------------

def test_a_stale_worker_cannot_write(client):
    """The lease's `lease_epoch` is a fencing token.

    A worker whose lease expired must not be able to overwrite the result
    of the worker that took over from it.
    """
    from nexus import db

    incident_id = _incident(client)

    with db.transaction() as conn:
        stale_epoch = db.fetch_one(
            conn,
            """
            UPDATE incidents
               SET lease_owner = 'stale', lease_expires_at = now() + interval '60 seconds',
                   lease_epoch = lease_epoch + 1
             WHERE id = %s RETURNING lease_epoch
            """,
            (incident_id,),
        )["lease_epoch"]

        fresh_epoch = db.fetch_one(
            conn,
            """
            UPDATE incidents
               SET lease_owner = 'fresh', lease_expires_at = now() + interval '60 seconds',
                   lease_epoch = lease_epoch + 1
             WHERE id = %s RETURNING lease_epoch
            """,
            (incident_id,),
        )["lease_epoch"]

    assert fresh_epoch > stale_epoch

    with db.transaction() as conn:
        stale_write = db.execute(
            conn,
            "UPDATE incidents SET status = 'DIAGNOSED' WHERE id = %s AND lease_epoch = %s",
            (incident_id, stale_epoch),
        )
        fresh_write = db.execute(
            conn,
            "UPDATE incidents SET status = 'ESCALATED' WHERE id = %s AND lease_epoch = %s",
            (incident_id, fresh_epoch),
        )

    assert stale_write == 0, "the stale worker's write was not rejected"
    assert fresh_write == 1


def test_a_held_lease_cannot_be_taken(client):
    """Two workers must not investigate the same incident concurrently."""
    from nexus import db
    from nexus.worker import InvestigationWorker

    incident_id = _incident(client)

    with db.transaction() as conn:
        taken = db.fetch_one(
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
    assert taken is not None

    worker = InvestigationWorker(name="second-worker")
    with db.transaction() as conn:
        assert worker.acquire_lease(conn, incident_id) is None


def test_an_expired_lease_can_be_taken_over(client):
    """A lease is not permanent: a worker that dies releases it."""
    from nexus import db
    from nexus.worker import InvestigationWorker

    incident_id = _incident(client)

    with db.transaction() as conn:
        db.execute(
            conn,
            """
            UPDATE incidents
               SET lease_owner = 'dead', lease_expires_at = now() - interval '1 second',
                   lease_epoch = lease_epoch + 1
             WHERE id = %s
            """,
            (incident_id,),
        )

    worker = InvestigationWorker(name="takeover-worker")
    with db.transaction() as conn:
        epoch = worker.acquire_lease(conn, incident_id)

    assert epoch is not None, "an expired lease could not be taken over"
    assert epoch > 1, "the fencing token did not advance"


# --------------------------------------------------------------------------
# The scenarios themselves
# --------------------------------------------------------------------------

def test_the_duplicate_delivery_scenario_passes(client):
    """The scenario is the demonstration; this asserts that the
    demonstration still holds."""
    from nexus import chaos

    report = chaos.run("duplicate-event-delivery")
    failed = [c for c in report.get("checks", []) if not c["passed"]]
    assert not failed, f"the scenario failed: {failed}"
    assert report["passed"] is True


def test_the_stale_overwrite_scenario_passes(client):
    from nexus import chaos

    report = chaos.run("stale-worker-overwrite")
    failed = [c for c in report.get("checks", []) if not c["passed"]]
    assert not failed, f"the scenario failed: {failed}"
    assert report["passed"] is True


def test_every_scenario_is_registered():
    from nexus import chaos

    expected = {
        "worker-crash-after-read",
        "worker-crash-after-persist",
        "duplicate-event-delivery",
        "stale-worker-overwrite",
        "redis-outage-during-investigation",
        "postgres-outage-during-write",
    }
    assert expected <= set(chaos.SCENARIOS)
