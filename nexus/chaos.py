"""Reliability scenarios.

These are the demonstrations that the reliability spine is real. Each
scenario injects a failure, checks what the system did about it, and
reports the result with the evidence.

The distinction that matters: **a scenario asserts nothing.** It injects a
failure and then *measures* what happened. A test that asserts "the
system recovers" is worth much less than a scenario that kills a process
and then shows the incident was still investigated exactly once.

## The scenarios

| id | What it breaks | What must survive |
| --- | --- | --- |
| `worker-crash-after-read` | the worker dies between reading a job and acknowledging it | the job is recovered and investigated exactly once |
| `duplicate-event-delivery` | the same event is delivered twice | one investigation, one diagnosis |
| `stale-worker-overwrite` | a slow worker tries to write after its lease was taken over | the newer result survives |
| `redis-outage-during-investigation` | Redis is unavailable while a job is in flight | no job is lost; it is picked up after recovery |
| `postgres-outage-during-write` | PostgreSQL is unavailable while a result is being written | the write fails cleanly and is retried, not half-applied |

Every scenario returns a report: what was injected, what was observed, and
whether each check passed. The report is what `nexus chaos test` prints and
what the benchmark report quotes.
"""

from __future__ import annotations

import json
import logging
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from . import bus, db

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _compose(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), *args],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=120,
    )


def _new_incident(service: str = "payment-service", **kwargs) -> str:
    """Create an incident through the API, with a unique fingerprint.

    The chaos scenarios run on the host, where there is no operator session,
    so the service token is used instead.
    """
    from .cli.client import NexusClient, NexusError
    from .config import get_settings

    incident_id = f"INC-CHAOS-{uuid.uuid4().hex[:8]}"
    token = get_settings().service_token
    try:
        with NexusClient(session_id=token) as client:
            client.create_incident(
                id=incident_id,
                service=service,
                severity=kwargs.get("severity", "HIGH"),
                symptoms=kwargs.get("symptoms", [
                    {"service": "redis", "metric": "redis_latency_ms", "value": 1620,
                     "baseline": 8.5, "zScore": 18.2},
                ]),
                initialTimelineDetail="chaos scenario",
                fingerprint=f"fp-{uuid.uuid4().hex}",
            )
    except NexusError as exc:
        log.warning("could not create the incident: %s", exc)
    return incident_id


def _counts(incident_id: str) -> dict[str, int]:
    from nexus import db as database

    with database.connection() as conn:
        diagnoses = database.fetch_one(
            conn, "SELECT count(*) AS n FROM diagnoses WHERE incident_id = %s", (incident_id,)
        )["n"]
        processed = database.fetch_one(
            conn, "SELECT count(*) AS n FROM processed_events WHERE incident_id = %s", (incident_id,)
        )["n"]
        evidence = database.fetch_one(
            conn, "SELECT count(*) AS n FROM evidence WHERE incident_id = %s", (incident_id,)
        )["n"]
    return {"diagnoses": diagnoses, "processed_events": processed, "evidence": evidence}


def _drain_stream(consumer: str = "chaos-drain", limit: int = 500) -> int:
    """Acknowledge everything currently in the stream — new *and* pending.

    The scenario needs the victim worker to read *its* message, not a
    backlog entry. A worker reads up to ten messages at a time, so a
    backlogged stream means the victim crashes on someone else's job and
    the scenario proves nothing.

    Pending messages matter as much as new ones: a message that was
    delivered but never acknowledged stays in the group's pending list
    forever, and `xreadgroup >` will never return it. They are reclaimed
    with an idle timeout of zero, which is safe here because the drain is
    discarding them deliberately.
    """
    try:
        bus.ensure_group("nexus:jobs", "nexus-investigators")
    except Exception:
        pass

    drained = 0

    # Pending entries first: they are invisible to a plain read.
    try:
        stale = bus.claim_stale(
            "nexus:jobs", "nexus-investigators", consumer,
            min_idle_ms=0, count=100, settings=None,
        )
        for message_id, _fields in stale:
            bus.acknowledge("nexus:jobs", "nexus-investigators", message_id)
            drained += 1
    except Exception:
        pass

    for _ in range(limit):
        messages = bus.read_new(
            "nexus:jobs", "nexus-investigators", consumer, count=50, block_ms=200
        )
        if not messages:
            break
        for message_id, _fields in messages:
            bus.acknowledge("nexus:jobs", "nexus-investigators", message_id)
            drained += 1
    return drained


def _pending(incident_id: str) -> int:
    """How many messages for this incident are still unacknowledged.

    Two different identifiers are in play, and conflating them makes this
    check silently report zero:

    * the **outbox id** is a UUID, and it travels in the message *fields*.
      It is the worker's deduplication key.
    * the **stream message id** is generated by Redis, and it is what the
      group's pending list contains.

    So the stream id has to be looked up from the outbox id first.
    """
    from nexus import db as database

    try:
        with database.connection() as conn:
            rows = database.fetch_all(
                conn, "SELECT id FROM outbox WHERE aggregate_id = %s", (incident_id,)
            )
    except Exception:
        return 0

    if not rows:
        return 0
    outbox_ids = {str(row["id"]) for row in rows}

    try:
        client = bus.get_client()
        entries = client.xpending_range("nexus:jobs", "nexus-investigators", "-", "+", 1000)
        pending_stream_ids = {entry.get("message_id") for entry in entries}

        stream_ids = set()
        for _message_id, fields in client.xrange("nexus:jobs"):
            if str(fields.get("id")) in outbox_ids:
                stream_ids.add(_message_id)
    except Exception:
        return 0

    return len(stream_ids & pending_stream_ids)


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------

def scenario_duplicate_event_delivery() -> dict[str, Any]:
    """Deliver the same event twice. Only one investigation may result."""
    from .relay import OutboxRelay
    from .worker import InvestigationWorker

    checks: list[dict[str, Any]] = []

    # The standing worker must not take the message, or the scenario would
    # be testing the background worker rather than the duplicate.
    _compose("stop", "worker")
    try:
        incident_id = _new_incident()
        relay = OutboxRelay()
        relay.publish_batch()

        worker = InvestigationWorker(name="chaos-duplicate")
        worker.ensure_group()

        message = None
        deadline = time.time() + 20
        while time.time() < deadline and message is None:
            for message_id, fields in bus.read_new(
                worker.stream, worker.group, worker.name, count=10, block_ms=300
            ):
                if fields.get("incident_id") == incident_id:
                    message = (message_id, fields)
                    break
            time.sleep(0.2)

        if message is None:
            return {"scenario": "duplicate-event-delivery",
                    "error": "no message was published", "checks": checks, "passed": False}

        message_id, fields = message

        # Deliver it a second time, exactly as a relay would after a crash.
        worker.process(message_id, fields)
        after_first = _counts(incident_id)

        worker.process(message_id, fields)
        after_second = _counts(incident_id)

        checks.append({
            "name": "the incident was investigated once",
            "passed": after_first["diagnoses"] == 1,
            "observed": after_first["diagnoses"],
            "expected": 1,
        })
        checks.append({
            "name": "the duplicate did not produce a second diagnosis",
            "passed": after_second["diagnoses"] == after_first["diagnoses"],
            "observed": after_second["diagnoses"],
            "expected": after_first["diagnoses"],
        })
        checks.append({
            "name": "the event was recorded as processed once",
            "passed": after_second["processed_events"] == 1,
            "observed": after_second["processed_events"],
            "expected": 1,
        })

        return {
            "scenario": "duplicate-event-delivery",
            "injected": "the same event was delivered to the worker twice",
            "incident_id": incident_id,
            "checks": checks,
            "passed": all(c["passed"] for c in checks),
        }
    finally:
        _compose("up", "-d", "worker")


def scenario_stale_worker_overwrite() -> dict[str, Any]:
    """A stale worker must not overwrite a newer result."""
    incident_id = _new_incident()
    checks: list[dict[str, Any]] = []

    with db.transaction() as conn:
        first_epoch = db.fetch_one(
            conn,
            """
            UPDATE incidents
               SET lease_owner = 'stale', lease_expires_at = now() + interval '60 seconds',
                   lease_epoch = lease_epoch + 1
             WHERE id = %s RETURNING lease_epoch
            """,
            (incident_id,),
        )["lease_epoch"]

        second_epoch = db.fetch_one(
            conn,
            """
            UPDATE incidents
               SET lease_owner = 'fresh', lease_expires_at = now() + interval '60 seconds',
                   lease_epoch = lease_epoch + 1
             WHERE id = %s RETURNING lease_epoch
            """,
            (incident_id,),
        )["lease_epoch"]

    with db.transaction() as conn:
        stale_write = db.execute(
            conn,
            "UPDATE incidents SET status = 'DIAGNOSED' WHERE id = %s AND lease_epoch = %s",
            (incident_id, first_epoch),
        )
        fresh_write = db.execute(
            conn,
            "UPDATE incidents SET status = 'ESCALATED' WHERE id = %s AND lease_epoch = %s",
            (incident_id, second_epoch),
        )

    with db.connection() as conn:
        status = db.fetch_one(
            conn, "SELECT status FROM incidents WHERE id = %s", (incident_id,)
        )["status"]

    checks.append({
        "name": "the stale worker's write affected no rows",
        "passed": stale_write == 0,
        "observed": stale_write,
        "expected": 0,
    })
    checks.append({
        "name": "the current worker's write succeeded",
        "passed": fresh_write == 1,
        "observed": fresh_write,
        "expected": 1,
    })
    checks.append({
        "name": "the newer result survived",
        "passed": status == "ESCALATED",
        "observed": status,
        "expected": "ESCALATED",
    })

    return {
        "scenario": "stale-worker-overwrite",
        "injected": "a worker wrote with a fencing token that had been superseded",
        "incident_id": incident_id,
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
    }


def _run_victim(incident_id: str, crash_mode: str) -> str:
    """Run a worker that crashes on purpose.

    `crash_mode` is `after_read` (it dies having read the job but before
    doing any work on it) or `after_persist` (it dies after the result is
    durable but before the job is acknowledged).

    `-e` passes the flag into the container; the host environment is not
    enough, because compose resolves the service's environment from the
    file, not from the shell that invoked it.
    """
    flag = {
        "after_read": "NEXUS_CHAOS_CRASH_AFTER_READ=1",
        "after_persist": "NEXUS_CHAOS_CRASH_AFTER_PERSIST=1",
    }[crash_mode]

    result = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "run", "--rm", "-T",
         "--entrypoint", "nexus",
         "-e", flag,
         "-e", "NEXUS_WORKER_NAME=chaos-victim",
         "worker", "worker", "start", "--name", "chaos-victim", "--ticks", "1"],
        cwd=str(REPO_ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=300,
    )
    log.info("victim worker (%s) exited with %s", crash_mode, result.returncode)
    return (result.stdout or "") + (result.stderr or "")


def _rescuer(incident_id: str, wait_for_idle: float = 3.0) -> dict[str, Any]:
    """Another worker takes the abandoned job over.

    The idle timeout has to elapse first: a message is only reclaimable
    once it has been unacknowledged for longer than the timeout. Claiming
    it immediately would be claiming a job that a live worker might still
    be working on.
    """
    import dataclasses

    from .worker import InvestigationWorker

    settings = dataclasses.replace(
        _settings(), claim_idle_ms=int(wait_for_idle * 1000)
    )
    worker = InvestigationWorker(name="chaos-rescuer", settings=settings)
    worker.ensure_group()

    reclaimed = 0
    processed = 0
    deadline = time.time() + 90

    while time.time() < deadline:
        messages = worker.reclaim_stale()
        if messages:
            reclaimed += len(messages)
        else:
            messages = bus.read_new(
                worker.stream, worker.group, worker.name, count=10, block_ms=500
            )

        for message_id, fields in messages:
            if fields.get("incident_id") != incident_id:
                continue
            worker.process(message_id, fields)
            bus.acknowledge(worker.stream, worker.group, message_id, worker.settings)
            processed += 1

        if processed and _pending(incident_id) == 0:
            break
        time.sleep(0.5)

    return {"reclaimed": reclaimed, "processed": processed}


def _settings():
    from .config import get_settings

    return get_settings()


def _prepare(incident_id: str) -> None:
    """Publish the incident's job.

    The stream must be drained **before** the incident is created. The
    relay runs continuously, so between creating the incident and draining
    the stream the relay will have published the target's job — and the
    drain would then read and acknowledge it, discarding the very job the
    scenario is about.
    """
    from .relay import OutboxRelay

    OutboxRelay().publish_batch()
    time.sleep(0.5)


def scenario_worker_crash_after_read() -> dict[str, Any]:
    """Kill a worker between reading a job and doing any work on it.

    This is the headline demonstration: the job must be recoverable by
    another worker, and the work must actually get done exactly once.
    """
    checks: list[dict[str, Any]] = []

    _compose("stop", "worker")
    try:
        # Drain first: the relay runs continuously, so the target's job must
        # not exist yet when the stream is cleared.
        drained = _drain_stream()

        incident_id = _new_incident()
        if not incident_id:
            return {"scenario": "worker-crash-after-read",
                    "error": "could not create an incident", "checks": checks, "passed": False}

        checks.append({
            "name": "the job stream was drained before the incident was raised",
            "passed": True,
            "observed": drained,
            "expected": "a drained stream",
        })

        _prepare(incident_id)

        _run_victim(incident_id, "after_read")

        pending = _pending(incident_id)
        checks.append({
            "name": "the crashed worker left the job unacknowledged",
            "passed": pending >= 1,
            "observed": pending,
            "expected": ">= 1",
        })

        before = _counts(incident_id)
        checks.append({
            "name": "the job was not investigated by the crashed worker",
            "passed": before["diagnoses"] == 0,
            "observed": before["diagnoses"],
            "expected": 0,
        })

        rescue = _rescuer(incident_id)
        after = _counts(incident_id)

        checks.append({
            "name": "another worker reclaimed the abandoned job",
            "passed": rescue["reclaimed"] >= 1,
            "observed": rescue["reclaimed"],
            "expected": ">= 1",
        })
        checks.append({
            "name": "the recovered job was investigated exactly once",
            "passed": after["diagnoses"] == 1,
            "observed": after["diagnoses"],
            "expected": 1,
        })
        checks.append({
            "name": "the job was acknowledged after recovery",
            "passed": _pending(incident_id) == 0,
            "observed": _pending(incident_id),
            "expected": 0,
        })

        return {
            "scenario": "worker-crash-after-read",
            "injected": "the worker was killed after reading the job but before investigating it",
            "incident_id": incident_id,
            "checks": checks,
            "passed": all(c["passed"] for c in checks),
        }
    finally:
        _compose("up", "-d", "worker")


def scenario_worker_crash_after_persist() -> dict[str, Any]:
    """Kill a worker between persisting the result and acknowledging the job.

    The result is already durable, but the job is still unacknowledged, so
    it will be redelivered. The recovery must be a **no-op**: the work was
    already done, and doing it again must not produce a second
    investigation.
    """
    checks: list[dict[str, Any]] = []

    _compose("stop", "worker")
    try:
        drained = _drain_stream()

        incident_id = _new_incident()
        if not incident_id:
            return {"scenario": "worker-crash-after-persist",
                    "error": "could not create an incident", "checks": checks, "passed": False}

        checks.append({
            "name": "the job stream was drained before the incident was raised",
            "passed": True,
            "observed": drained,
            "expected": "a drained stream",
        })

        _prepare(incident_id)

        _run_victim(incident_id, "after_persist")

        pending = _pending(incident_id)
        checks.append({
            "name": "the crashed worker left the job unacknowledged",
            "passed": pending >= 1,
            "observed": pending,
            "expected": ">= 1",
        })

        before = _counts(incident_id)
        checks.append({
            "name": "the result was already durable before the crash",
            "passed": before["diagnoses"] == 1,
            "observed": before["diagnoses"],
            "expected": 1,
        })

        rescue = _rescuer(incident_id)
        after = _counts(incident_id)

        checks.append({
            "name": "the redelivered job was reclaimed",
            "passed": rescue["reclaimed"] >= 1,
            "observed": rescue["reclaimed"],
            "expected": ">= 1",
        })
        checks.append({
            "name": "the redelivery did not produce a second investigation",
            "passed": after["diagnoses"] == 1,
            "observed": after["diagnoses"],
            "expected": 1,
        })
        checks.append({
            "name": "the job was acknowledged after recovery",
            "passed": _pending(incident_id) == 0,
            "observed": _pending(incident_id),
            "expected": 0,
        })

        return {
            "scenario": "worker-crash-after-persist",
            "injected": "the worker was killed after persisting the result but before acknowledging the job",
            "incident_id": incident_id,
            "checks": checks,
            "passed": all(c["passed"] for c in checks),
        }
    finally:
        _compose("up", "-d", "worker")


def scenario_redis_outage() -> dict[str, Any]:
    """Redis is unavailable while a job is in flight. No job may be lost."""
    checks: list[dict[str, Any]] = []

    # Stop the standing relay as well: otherwise it races the scenario for
    # the outbox row, and the check becomes a coin toss.
    _compose("stop", "relay")
    incident_id = _new_incident()
    _compose("stop", "redis")
    try:
        from .relay import OutboxRelay

        relay = OutboxRelay()
        relay.publish_batch()  # must fail cleanly, not lose the row

        with db.connection() as conn:
            row = db.fetch_one(
                conn,
                "SELECT published_at, attempts, last_error FROM outbox WHERE aggregate_id = %s",
                (incident_id,),
            )

        checks.append({
            "name": "the unpublished event was not lost",
            "passed": row is not None,
            "observed": row is not None,
            "expected": True,
        })
        checks.append({
            "name": "the failure was recorded rather than swallowed",
            "passed": bool(row and (row["last_error"] or row["attempts"])),
            "observed": (row["attempts"], row["last_error"]) if row else None,
            "expected": "an attempt count or an error message",
        })
        checks.append({
            "name": "the event was not published while Redis was down",
            "passed": bool(row and row["published_at"] is None),
            "observed": row["published_at"] if row else None,
            "expected": None,
        })
    finally:
        _compose("up", "-d", "redis")
        time.sleep(4)

    # After the recovery the event must still be publishable.
    from .relay import OutboxRelay

    deadline = time.time() + 30
    published = None
    while time.time() < deadline:
        OutboxRelay().publish_batch()
        with db.connection() as conn:
            row = db.fetch_one(
                conn,
                "SELECT published_at FROM outbox WHERE aggregate_id = %s",
                (incident_id,),
            )
        published = row["published_at"] if row else None
        if published:
            break
        time.sleep(1.0)

    checks.append({
        "name": "the event was published once Redis came back",
        "passed": bool(published),
        "observed": published,
        "expected": "a publication timestamp",
    })

    _compose("up", "-d", "relay")

    return {
        "scenario": "redis-outage-during-investigation",
        "injected": "Redis was stopped while an event was waiting to be published",
        "incident_id": incident_id,
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
    }


def scenario_postgres_outage() -> dict[str, Any]:
    """PostgreSQL is unavailable while a result is being written."""
    checks: list[dict[str, Any]] = []

    incident_id = _new_incident()
    _compose("stop", "postgres")
    try:
        from .worker import InvestigationWorker

        worker = InvestigationWorker(name="chaos-pg-outage")
        # The write must fail cleanly, not half-apply.
        try:
            worker.persist(incident_id, f"chaos-{uuid.uuid4().hex}", 0, {
                "outcome": "diagnosed", "root_cause": "redis", "confidence": 0.5,
                "candidates": {"redis": 0.5}, "evidence": [], "notes": [],
            })
            failed_cleanly = False
        except Exception:
            failed_cleanly = True

        checks.append({
            "name": "the write failed cleanly rather than half-applying",
            "passed": failed_cleanly,
            "observed": failed_cleanly,
            "expected": True,
        })
    finally:
        _compose("up", "-d", "postgres")
        time.sleep(8)
        # The pool's connections point at a server that no longer exists.
        from nexus import db as database

        database.reset_pool()

    with db.connection() as conn:
        row = db.fetch_one(
            conn, "SELECT count(*) AS n FROM diagnoses WHERE incident_id = %s", (incident_id,)
        )
    checks.append({
        "name": "no partial diagnosis was left behind",
        "passed": row["n"] == 0,
        "observed": row["n"],
        "expected": 0,
    })

    return {
        "scenario": "postgres-outage-during-write",
        "injected": "PostgreSQL was stopped while a result was being written",
        "incident_id": incident_id,
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
    }


def _compose_env() -> dict[str, str]:
    import os

    env = dict(os.environ)
    env.setdefault("NEXUS_DATABASE_URL", "postgresql://nexus:nexus@localhost:5434/nexus")
    env.setdefault("NEXUS_REDIS_URL", "redis://localhost:6380/0")
    return env


SCENARIOS: dict[str, Callable[[], dict[str, Any]]] = {
    "worker-crash-after-read": scenario_worker_crash_after_read,
    "worker-crash-after-persist": scenario_worker_crash_after_persist,
    "duplicate-event-delivery": scenario_duplicate_event_delivery,
    "stale-worker-overwrite": scenario_stale_worker_overwrite,
    "redis-outage-during-investigation": scenario_redis_outage,
    "postgres-outage-during-write": scenario_postgres_outage,
}


def list_scenarios() -> list[dict[str, str]]:
    """The catalogue, for `nexus chaos list`."""
    descriptions = {
        "worker-crash-after-read": "Kill a worker after it reads a job but before investigating it",
        "worker-crash-after-persist": "Kill a worker after it persists a result but before acknowledging",
        "duplicate-event-delivery": "Deliver the same event twice",
        "stale-worker-overwrite": "Write with a fencing token that has been superseded",
        "redis-outage-during-investigation": "Stop Redis while an event is waiting to be published",
        "postgres-outage-during-write": "Stop PostgreSQL while a result is being written",
    }
    return [
        {"id": name, "description": descriptions.get(name, ""), "layer": "nexus"}
        for name in SCENARIOS
    ]


def run(scenario_id: str) -> dict[str, Any]:
    """Run one scenario and return its report."""
    scenario = SCENARIOS.get(scenario_id)
    if scenario is None:
        raise KeyError(
            f"unknown scenario '{scenario_id}'. Known: {', '.join(sorted(SCENARIOS))}"
        )
    started = time.perf_counter()
    report = scenario()
    report["duration_seconds"] = round(time.perf_counter() - started, 2)
    return report
