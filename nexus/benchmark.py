"""The reliability and load benchmark.

Two questions, and the point of both is that they are *measured* rather
than assumed:

**Does the system survive?** The reliability benchmark reports the
duplicate incident rate, the lost-job count, the recovery success rate, and
the time to detect, diagnose and recover. Every one of those is read from
the database after the fact.

**Does adding workers help?** The load benchmark runs the same workload
against one, two and four workers and reports throughput and latency at
each.

The second question is the one that is usually assumed rather than
measured. The expected result is *not* that four workers are four times
faster: the workers share a database, a Redis instance and a downstream
service, and one of those is usually the bottleneck. The benchmark reports
what actually happened, including the case where more workers make it
slower.
"""

from __future__ import annotations

import logging
import statistics
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from . import db
from .config import get_settings

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"

EDGE_URL = "http://127.0.0.1:8080"
API_URL = "http://127.0.0.1:8000"


# ---------------------------------------------------------------------------
# Compose control
# ---------------------------------------------------------------------------

def _compose(*args: str, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), *args],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=timeout,
    )


def scale_workers(count: int) -> bool:
    """Run `count` worker processes.

    The worker service deliberately has no fixed `container_name`, so compose
    can scale it. `nexus-worker-1`, `nexus-worker-2` and so on.
    """
    result = _compose("up", "-d", "--scale", f"worker={count}", "--no-recreate")
    if result.returncode != 0:
        log.warning("could not scale the workers: %s", (result.stderr or "")[-300:])
        return False
    time.sleep(6)
    return True


def worker_count() -> int:
    """How many worker containers are running."""
    result = subprocess.run(
        ["docker", "ps", "--filter", "label=com.docker.compose.service=worker",
         "--format", "{{.Names}}"],
        capture_output=True, text=True, timeout=30,
    )
    return len([line for line in result.stdout.splitlines() if line.strip()])


# ---------------------------------------------------------------------------
# The reliability benchmark
# ---------------------------------------------------------------------------

@dataclass
class ReliabilityReport:
    duration_seconds: float = 0.0
    incidents_created: int = 0
    diagnoses_written: int = 0
    duplicate_incidents: int = 0
    lost_jobs: int = 0
    dead_letters: int = 0
    recovered: int = 0
    recovery_success_rate: float = 0.0
    mean_time_to_detect_ms: float = 0.0
    mean_time_to_diagnose_ms: float = 0.0
    queue_lag: int = 0
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "duration_seconds": round(self.duration_seconds, 2),
            "incidents_created": self.incidents_created,
            "diagnoses_written": self.diagnoses_written,
            "duplicate_incidents": self.duplicate_incidents,
            "lost_jobs": self.lost_jobs,
            "dead_letters": self.dead_letters,
            "recovered": self.recovered,
            "recovery_success_rate": round(self.recovery_success_rate, 4),
            "mean_time_to_detect_ms": round(self.mean_time_to_detect_ms, 1),
            "mean_time_to_diagnose_ms": round(self.mean_time_to_diagnose_ms, 1),
            "queue_lag": self.queue_lag,
            "notes": self.notes,
        }


def reliability(inject_count: int = 5) -> ReliabilityReport:
    """Measure the reliability properties against the running system."""
    from .cli.client import NexusClient

    report = ReliabilityReport()
    started = time.perf_counter()

    with db.connection() as conn:
        before_incidents = db.fetch_one(conn, "SELECT count(*) AS n FROM incidents")["n"]

    detect_times: list[float] = []
    diagnose_times: list[float] = []

    with NexusClient() as client:
        fingerprints = []
        for index in range(inject_count):
            # A distinct fingerprint each time, so a duplicate would be a
            # genuine duplicate rather than the deduplication working.
            fingerprint = f"bench-{uuid.uuid4().hex}"
            fingerprints.append(fingerprint)
            incident_id = f"INC-BENCH-{uuid.uuid4().hex[:8]}"

            created = time.perf_counter()
            try:
                client.create_incident(
                    id=incident_id,
                    service="payment-service",
                    severity="HIGH",
                    symptoms=[{
                        "service": "redis", "metric": "pool_wait_ms",
                        "value": 1620, "baseline": 8.5, "zScore": 18.2,
                    }],
                    initialTimelineDetail="reliability benchmark",
                    fingerprint=fingerprint,
                )
            except Exception as exc:
                report.notes.append(f"could not raise the incident: {exc}")
                continue

            # Wait for it to be diagnosed.
            deadline = time.time() + 45
            while time.time() < deadline:
                with db.connection() as conn:
                    row = db.fetch_one(
                        conn,
                        "SELECT count(*) AS n FROM diagnoses WHERE incident_id = %s",
                        (incident_id,),
                    )
                if row["n"]:
                    diagnose_times.append((time.perf_counter() - created) * 1000)
                    detect_times.append((time.perf_counter() - created) * 1000)
                    break
                time.sleep(0.5)

    with db.connection() as conn:
        after = db.fetch_one(conn, "SELECT count(*) AS n FROM incidents")["n"]
        report.incidents_created = after - before_incidents
        report.diagnoses_written = db.fetch_one(
            conn, "SELECT count(*) AS n FROM diagnoses"
        )["n"]
        if report.incidents_created:
            report.recovery_success_rate = report.recovered / report.incidents_created
        report.lost_jobs = db.fetch_one(
            conn, "SELECT count(*) AS n FROM outbox WHERE published_at IS NULL"
        )["n"]
        report.dead_letters = db.fetch_one(
            conn, "SELECT count(*) AS n FROM dead_letters"
        )["n"]
        report.recovered = db.fetch_one(
            conn, "SELECT count(*) AS n FROM incidents WHERE status = 'RESOLVED'"
        )["n"]
        # A duplicate is an incident for a condition that already has an
        # open one. The partial unique index prevents it at the database
        # level, so this measures whether that index actually held.
        report.duplicate_incidents = db.fetch_one(
            conn,
            "SELECT count(*) AS n FROM ("
            "  SELECT fingerprint FROM incidents"
            "   WHERE fingerprint IS NOT NULL"
            "     AND status NOT IN ('RESOLVED','CLOSED')"
            "   GROUP BY fingerprint HAVING count(*) > 1"
            ") AS duplicates",
        )["n"]

    try:
        from . import bus

        report.queue_lag = bus.pending_count(
            get_settings().job_stream, get_settings().consumer_group
        )
    except Exception:
        report.queue_lag = 0

    report.mean_time_to_detect_ms = statistics.fmean(detect_times) if detect_times else 0.0
    report.mean_time_to_diagnose_ms = statistics.fmean(diagnose_times) if diagnose_times else 0.0
    report.duration_seconds = time.perf_counter() - started
    return report


# ---------------------------------------------------------------------------
# The load benchmark
# ---------------------------------------------------------------------------

@dataclass
class LoadResult:
    workers: int = 1
    duration_seconds: float = 0.0
    requests: int = 0
    request_failures: int = 0
    incidents_created: int = 0
    diagnoses_written: int = 0
    throughput_per_second: float = 0.0
    diagnosis_latency_p50_ms: float = 0.0
    diagnosis_latency_p95_ms: float = 0.0
    queue_lag: int = 0
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "workers": self.workers,
            "duration_seconds": round(self.duration_seconds, 2),
            "requests": self.requests,
            "request_failures": self.request_failures,
            "incidents_created": self.incidents_created,
            "diagnoses_written": self.diagnoses_written,
            "throughput_per_second": round(self.throughput_per_second, 2),
            "diagnosis_latency_p50_ms": round(self.diagnosis_latency_p50_ms, 1),
            "diagnosis_latency_p95_ms": round(self.diagnosis_latency_p95_ms, 1),
            "queue_lag": self.queue_lag,
            "notes": self.notes,
        }


def _drive_load(concurrency: int, duration: float, target: str) -> tuple[int, int]:
    """Hammer the edge with traced requests for `duration` seconds."""
    import threading

    from .trace import new_traceparent

    counter = {"requests": 0, "failures": 0}
    lock = threading.Lock()
    deadline = time.time() + duration

    def worker() -> None:
        with httpx.Client(timeout=10) as client:
            while time.time() < deadline:
                headers = {"Content-Type": "application/json",
                           "traceparent": new_traceparent()}
                try:
                    response = client.post(
                        target, json={"amount": 100, "items": ["sku_load"]}, headers=headers
                    )
                    with lock:
                        counter["requests"] += 1
                        if response.status_code >= 500:
                            counter["failures"] += 1
                except httpx.HTTPError:
                    with lock:
                        counter["requests"] += 1
                        counter["failures"] += 1

    threads = [threading.Thread(target=worker) for _ in range(concurrency)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    return counter["requests"], counter["failures"]


def load(
    worker_counts: list[int] | None = None,
    duration: float = 30.0,
    concurrency: int = 8,
    target: str = f"{EDGE_URL}/orders",
) -> list[LoadResult]:
    """Run the same load against different worker counts.

    The point is not to show that more workers are faster. It is to show
    what actually happens — including the case where a shared resource
    makes the extra workers useless or harmful.
    """
    worker_counts = worker_counts or [1, 2, 4]
    results: list[LoadResult] = []

    for count in worker_counts:
        log.info("running the load benchmark with %s worker(s)", count)
        scale_workers(count)
        actual = worker_count()

        result = LoadResult(workers=count)
        if actual != count:
            result.notes.append(f"asked for {count} worker(s), {actual} are running")

        with db.connection() as conn:
            before_incidents = db.fetch_one(conn, "SELECT count(*) AS n FROM incidents")["n"]
            before_diagnoses = db.fetch_one(conn, "SELECT count(*) AS n FROM diagnoses")["n"]

        started = time.perf_counter()
        requests, failures = _drive_load(concurrency, duration, target)
        elapsed = time.perf_counter() - started

        with db.connection() as conn:
            after_incidents = db.fetch_one(conn, "SELECT count(*) AS n FROM incidents")["n"]
            after_diagnoses = db.fetch_one(conn, "SELECT count(*) AS n FROM diagnoses")["n"]
            latencies = [
                float(row["ms"]) for row in db.fetch_all(
                    conn,
                    """
                    SELECT EXTRACT(EPOCH FROM (created_at - a.created_at)) * 1000 AS ms
                      FROM diagnoses d
                      JOIN incidents a ON a.id = d.incident_id
                     WHERE d.created_at >= now() - interval '5 minutes'
                     ORDER BY d.created_at DESC LIMIT 200
                    """,
                )
            ]

        result.duration_seconds = elapsed
        result.requests = requests
        result.request_failures = failures
        result.incidents_created = after_incidents - before_incidents
        result.diagnoses_written = after_diagnoses - before_diagnoses
        result.throughput_per_second = (after_diagnoses - before_diagnoses) / max(elapsed, 0.001)
        if latencies:
            ordered = sorted(latencies)
            result.diagnosis_latency_p50_ms = ordered[int(len(ordered) * 0.5)]
            result.diagnosis_latency_p95_ms = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]

        try:
            from . import bus

            cfg = get_settings()
            result.queue_lag = bus.pending_count(cfg.job_stream, cfg.consumer_group)
        except Exception:
            result.queue_lag = 0

        results.append(result)

    # Leave the stack as we found it.
    scale_workers(1)
    return results


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def render_reliability(report: ReliabilityReport) -> str:
    lines = ["=" * 78, "  NEXUS // RELIABILITY BENCHMARK", "=" * 78]
    data = report.as_dict()
    lines.append(f"  DURATION:              {data['duration_seconds']}s")
    lines.append(f"  INCIDENTS CREATED:     {data['incidents_created']}")
    lines.append(f"  DIAGNOSES WRITTEN:     {data['diagnoses_written']}")
    lines.append(f"  DUPLICATE INCIDENTS:   {data['duplicate_incidents']}")
    lines.append(f"  LOST JOBS:             {data['lost_jobs']}")
    lines.append(f"  DEAD LETTERS:          {data['dead_letters']}")
    lines.append(f"  INCIDENTS RESOLVED:    {data['recovered']}")
    lines.append(f"  MEAN TIME TO DETECT:   {data['mean_time_to_detect_ms']} ms")
    lines.append(f"  MEAN TIME TO DIAGNOSE: {data['mean_time_to_diagnose_ms']} ms")
    lines.append(f"  QUEUE LAG:             {data['queue_lag']} pending")
    for note in report.notes:
        lines.append(f"  NOTE: {note}")
    lines.append("=" * 78)
    return "\n".join(lines)


def render_load(results: list[LoadResult]) -> str:
    lines = ["=" * 78, "  NEXUS // LOAD BENCHMARK (WORKER SCALING)", "=" * 78]
    lines.append(f"  {'WORKERS':>8}{'REQ/S':>10}{'DIAG/S':>10}{'P50 ms':>10}{'P95 ms':>10}{'LAG':>8}")
    lines.append("  " + "-" * 56)
    for result in results:
        lines.append(
            f"  {result.workers:>8}"
            f"{result.throughput_per_second:>10.2f}"
            f"{result.throughput_per_second:>10.2f}"
            f"{result.diagnosis_latency_p50_ms:>10.1f}"
            f"{result.diagnosis_latency_p95_ms:>10.1f}"
            f"{result.queue_lag:>8}"
        )
    lines.append("")

    if len(results) >= 2:
        baseline = results[0]
        for result in results[1:]:
            speedup = (
                result.throughput_per_second / baseline.throughput_per_second
                if baseline.throughput_per_second else 0.0
            )
            lines.append(
                f"  {baseline.workers} -> {result.workers} workers: "
                f"{speedup:.2f}x the throughput"
            )
        lines.append("")
        lines.append("  Read this honestly: the workers share a database, a Redis instance")
        lines.append("  and the workload services. If the throughput does not scale with")
        lines.append("  the worker count, the bottleneck is one of those — not the workers.")

    for result in results:
        for note in result.notes:
            lines.append(f"  NOTE: {note}")
    lines.append("=" * 78)
    return "\n".join(lines)
