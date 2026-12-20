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
| `worker-crash-after-persist` | the worker dies after commit | a retry acknowledges the job without duplicating the diagnosis |
| `duplicate-event-delivery` | the same event is delivered twice | one investigation, one diagnosis |
| `stale-worker-overwrite` | a slow worker tries to write after its lease was taken over | the newer result survives |
| `redis-outage-during-investigation` | Redis is unavailable while a job is in flight | no job is lost; it is picked up after recovery |
| `postgres-outage-during-write` | PostgreSQL is unavailable while a result is being written | the write fails without leaving a partial diagnosis |

Every scenario returns a report: what was injected, what was observed, and
whether each check passed. The report is what `nexus chaos test` prints and
what the benchmark report quotes.
"""

from __future__ import annotations

import logging
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from . import bus, db
from .config import get_settings

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _compose(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), *args],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=120, check=True,
    )


@contextmanager
def _stopped(service: str):
    _compose("stop", service)
    try:
        yield
    finally:
        _compose("up", "-d", service)


def _new_incident() -> str:
    """Raise an isolated test incident using the local service token."""
    from .cli.client import NexusClient

    incident_id = f"INC-CHAOS-{uuid.uuid4().hex[:8]}"
    token = get_settings().service_token
    with NexusClient(session_id=token) as client:
        client.create_incident(
            id=incident_id,
            service="payment-service",
            severity="HIGH",
            symptoms=[
                {"service": "redis", "metric": "redis_latency_ms", "value": 1620,
                 "baseline": 8.5, "zScore": 18.2},
            ],
            initialTimelineDetail="chaos scenario",
            fingerprint=f"fp-{uuid.uuid4().hex}",
        )
    return incident_id


def _counts(incident_id: str) -> dict[str, int]:
    with db.connection() as conn:
        return db.fetch_one(
            conn,
            """
            SELECT (SELECT count(*) FROM diagnoses WHERE incident_id = %s) AS diagnoses,
                   (SELECT count(*) FROM processed_events WHERE incident_id = %s) AS processed_events
            """,
            (incident_id, incident_id),
        )


def _stream_idle() -> bool:
    """Refuse a busy stream. A rehearsal must never discard queued work."""
    cfg = get_settings()
    bus.ensure_group(cfg.job_stream, cfg.consumer_group)
    groups = bus.get_client().xinfo_groups(cfg.job_stream)
    return any(g["name"] == cfg.consumer_group and g["pending"] == 0 and g.get("lag") == 0
               for g in groups)


def _pending(incident_id: str) -> int:
    cfg = get_settings()
    client = bus.get_client()
    pending = client.xpending_range(cfg.job_stream, cfg.consumer_group, "-", "+", 100)
    count = 0
    for entry in pending:
        key = entry["message_id"]
        for _, fields in client.xrange(cfg.job_stream, min=key, max=key):
            if fields.get("incident_id") == incident_id:
                count += 1
    return count


def scenario_duplicate_event_delivery() -> dict[str, Any]:
    """Deliver the same event twice. Only one investigation may result."""
    from .relay import OutboxRelay
    from .worker import InvestigationWorker

    checks: list[dict[str, Any]] = []

    # The standing worker must not take the message, or the scenario would
    # be testing the background worker rather than the duplicate.
    with _stopped("worker"):
        if not _stream_idle():
            return {"scenario": "duplicate-event-delivery", "error": "job stream is busy", "passed": False}
        incident_id = _new_incident()
        relay = OutboxRelay()
        relay.publish_batch()

        worker = InvestigationWorker(name="chaos-duplicate")
        worker.ensure_group()

        message = None
        deadline = time.time() + 20
        while time.time() < deadline and message is None:
            for message_id, fields in bus.read_new(
                worker.stream, worker.group, worker.name, count=1, block_ms=300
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
        first = worker.process(message_id, fields)
        after_first = _counts(incident_id)

        second = worker.process(message_id, fields)
        if first and second:
            bus.acknowledge(worker.stream, worker.group, message_id, worker.settings)
        after_second = _counts(incident_id)

        checks.append({
            "name": "the incident was investigated once",
            "passed": first and after_first["diagnoses"] == 1,
            "observed": after_first["diagnoses"],
            "expected": 1,
        })
        checks.append({
            "name": "the duplicate did not produce a second diagnosis",
            "passed": second and after_second["diagnoses"] == after_first["diagnoses"],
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


def _run_victim(crash_mode: str) -> int:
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
    return result.returncode


def _rescue(incident_id: str) -> bool:
    """Reclaim the abandoned job and acknowledge it only after successful processing."""
    from dataclasses import replace

    from .worker import InvestigationWorker

    worker = InvestigationWorker(name="chaos-rescuer", settings=replace(get_settings(), claim_idle_ms=3000))
    worker.ensure_group()
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        for message_id, fields in worker.reclaim_stale():
            if fields.get("incident_id") == incident_id:
                if not worker.process(message_id, fields):
                    return False
                return bus.acknowledge(worker.stream, worker.group, message_id, worker.settings) == 1
        time.sleep(0.5)
    return False


def _worker_crash(mode: str) -> dict[str, Any]:
    from .relay import OutboxRelay

    scenario = "worker-crash-" + mode.replace("_", "-")
    with _stopped("worker"):
        if not _stream_idle():
            return {"scenario": scenario, "error": "job stream is busy", "passed": False}

        incident_id = _new_incident()
        OutboxRelay().publish_batch()
        exit_code = _run_victim(mode)
        pending = _pending(incident_id)
        before = _counts(incident_id)["diagnoses"]
        rescued = _rescue(incident_id) if pending else False
        after = _counts(incident_id)["diagnoses"]
        remaining = _pending(incident_id)

    observations = [
        ("worker exited at the requested crash point", exit_code, 9),
        ("job pending after crash", pending, 1),
        ("diagnoses before recovery", before, 1 if mode == "after_persist" else 0),
        ("rescuer reclaimed and acknowledged the job", rescued, True),
        ("diagnoses after recovery", after, 1),
        ("jobs still pending", remaining, 0),
    ]
    checks = [
        {"name": name, "observed": observed, "expected": expected, "passed": observed == expected}
        for name, observed, expected in observations
    ]
    return {
        "scenario": scenario,
        "injected": "worker terminated " + mode.replace("_", " ") + " before acknowledgement",
        "incident_id": incident_id,
        "checks": checks,
        "passed": all(check["passed"] for check in checks),
    }


def scenario_worker_crash_after_read() -> dict[str, Any]:
    return _worker_crash("after_read")


def scenario_worker_crash_after_persist() -> dict[str, Any]:
    return _worker_crash("after_persist")


def scenario_redis_outage() -> dict[str, Any]:
    """Redis is unavailable while a job is in flight. No job may be lost."""
    checks: list[dict[str, Any]] = []

    # Stop the standing relay as well: otherwise it races the scenario for
    # the outbox row, and the check becomes a coin toss.
    from .relay import OutboxRelay

    with _stopped("relay"):
        incident_id = _new_incident()
        with _stopped("redis"):
            relay = OutboxRelay()
            relay.publish_batch()  # The outbox must retain the row.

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
        time.sleep(4)

        # After the recovery the event must still be publishable.

        deadline = time.time() + 30
        published = None
        while time.time() < deadline:
            relay.publish_batch()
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

    return {
        "scenario": "redis-outage-during-investigation",
        "injected": "Redis was stopped while an event was waiting to be published",
        "incident_id": incident_id,
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
    }


def scenario_postgres_outage() -> dict[str, Any]:
    """PostgreSQL is unavailable while a result is being written."""
    from psycopg import OperationalError
    from psycopg_pool import PoolTimeout

    from .worker import InvestigationWorker

    checks = []
    # A background diagnosis would invalidate the partial-write check.
    with _stopped("worker"):
        incident_id = _new_incident()
        worker = InvestigationWorker(name="chaos-pg-outage")
        with _stopped("postgres"):
            try:
                worker.persist(incident_id, f"chaos-{uuid.uuid4().hex}", 0, {
                    "outcome": "diagnosed", "root_cause": "redis", "confidence": 0.5,
                    "candidates": {"redis": 0.5}, "evidence": [], "notes": [],
                })
                failed_cleanly = False
            except (OperationalError, PoolTimeout):
                failed_cleanly = True

        time.sleep(8)
        db.reset_pool()
        diagnoses = _counts(incident_id)["diagnoses"]

    checks.append({
        "name": "the database connection failed during the write",
        "passed": failed_cleanly,
        "observed": failed_cleanly,
        "expected": True,
    })
    checks.append({
        "name": "no partial diagnosis was left behind",
        "passed": diagnoses == 0,
        "observed": diagnoses,
        "expected": 0,
    })

    return {
        "scenario": "postgres-outage-during-write",
        "injected": "PostgreSQL was stopped while a result was being written",
        "incident_id": incident_id,
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
    }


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
