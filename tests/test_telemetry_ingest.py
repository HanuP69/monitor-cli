"""Telemetry ingestion: idempotency and schema.

These exercise the live stack. They skip themselves, loudly, when it is not
running.

The property under test is the one that matters for reliability: **a retried
batch must not duplicate a row**. At-least-once delivery is the property
that makes crash recovery possible, so the ingest path has to be idempotent
or every retry corrupts the evidence.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest


def _stack_available() -> tuple[bool, str]:
    try:
        import httpx

        response = httpx.get("http://127.0.0.1:8000/api/ingest/stats", timeout=5)
        if response.status_code != 200:
            return False, f"the API returned {response.status_code}"
        return True, ""
    except Exception as exc:
        return False, f"the NEXUS API is not reachable ({exc}) — run 'nexus up'"


AVAILABLE, REASON = _stack_available()

pytestmark = pytest.mark.skipif(not AVAILABLE, reason=REASON)


@pytest.fixture(scope="module")
def api():
    import httpx

    with httpx.Client(base_url="http://127.0.0.1:8000", timeout=15) as client:
        yield client


def _iso(offset_seconds: float = 0.0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat()


# --------------------------------------------------------------------------
# Spans
# --------------------------------------------------------------------------

def test_a_span_is_ingested_and_can_be_read_back(api):
    trace_id = uuid.uuid4().hex
    span_id = uuid.uuid4().hex[:16]

    response = api.post("/api/ingest/spans", json={"spans": [{
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_span_id": None,
        "service": "test-service",
        "name": "test span",
        "kind": "1",
        "start_time": _iso(),
        "duration_ms": 12.5,
        "status_code": "OK",
        "attributes": {"http.method": "GET"},
    }]})
    assert response.status_code == 200

    trace = api.get(f"/api/ingest/traces/{trace_id}").json()
    assert len(trace["spans"]) == 1
    span = trace["spans"][0]
    assert span["service"] == "test-service"
    assert span["name"] == "test span"
    assert span["duration_ms"] == pytest.approx(12.5)
    assert span["attributes"]["http.method"] == "GET"


def test_re_ingesting_the_same_span_does_not_duplicate_it(api):
    """Idempotency. The span is keyed by (trace_id, span_id)."""
    trace_id = uuid.uuid4().hex
    span_id = uuid.uuid4().hex[:16]
    payload = {"spans": [{
        "trace_id": trace_id,
        "span_id": span_id,
        "service": "test-service",
        "name": "idempotent span",
        "start_time": _iso(),
        "duration_ms": 1.0,
    }]}

    api.post("/api/ingest/spans", json=payload)
    api.post("/api/ingest/spans", json=payload)
    api.post("/api/ingest/spans", json=payload)

    trace = api.get(f"/api/ingest/traces/{trace_id}").json()
    assert len(trace["spans"]) == 1, "a retried batch duplicated the span"


def test_a_span_update_overwrites_the_previous_version(api):
    trace_id = uuid.uuid4().hex
    span_id = uuid.uuid4().hex[:16]
    base = {"trace_id": trace_id, "span_id": span_id, "service": "test-service",
            "name": "v1", "start_time": _iso()}

    api.post("/api/ingest/spans", json={"spans": [base]})
    api.post("/api/ingest/spans", json={"spans": [{**base, "name": "v2"}]})

    trace = api.get(f"/api/ingest/traces/{trace_id}").json()
    assert len(trace["spans"]) == 1
    assert trace["spans"][0]["name"] == "v2"


def test_durations_are_serialised_as_numbers(api):
    """PostgreSQL NUMERIC must not reach the client as a string."""
    trace_id = uuid.uuid4().hex
    api.post("/api/ingest/spans", json={"spans": [{
        "trace_id": trace_id,
        "span_id": uuid.uuid4().hex[:16],
        "service": "test-service",
        "name": "numeric span",
        "start_time": _iso(),
        "duration_ms": 25.4,
    }]})

    span = api.get(f"/api/ingest/traces/{trace_id}").json()["spans"][0]
    assert isinstance(span["duration_ms"], float)
    assert span["duration_ms"] == pytest.approx(25.4)


def test_an_oversized_batch_is_rejected(api):
    spans = [{
        "trace_id": uuid.uuid4().hex,
        "span_id": uuid.uuid4().hex[:16],
        "service": "test-service",
        "name": "flood",
        "start_time": _iso(),
    } for _ in range(2100)]

    response = api.post("/api/ingest/spans", json={"spans": spans})
    assert response.status_code == 413


# --------------------------------------------------------------------------
# Log events
# --------------------------------------------------------------------------

def test_a_log_event_is_ingested_with_its_trace_context(api):
    trace_id = uuid.uuid4().hex
    event_id = str(uuid.uuid4())

    response = api.post("/api/ingest/logs", json={"events": [{
        "event_id": event_id,
        "ts": _iso(),
        "level": "ERROR",
        "service": "test-service",
        "trace_id": trace_id,
        "event_code": "POOL_EXHAUSTED",
        "message": "connection pool exhausted",
        "fields": {"pool_size": 100},
    }]})
    assert response.status_code == 200

    trace = api.get(f"/api/ingest/traces/{trace_id}").json()
    assert len(trace["events"]) == 1
    event = trace["events"][0]
    assert event["event_code"] == "POOL_EXHAUSTED"
    assert event["level"] == "ERROR"
    assert event["fields"]["pool_size"] == 100


def test_re_ingesting_a_log_event_does_not_duplicate_it(api):
    """Log events are keyed by their producer-assigned event_id."""
    trace_id = uuid.uuid4().hex
    event_id = str(uuid.uuid4())
    payload = {"events": [{
        "event_id": event_id,
        "ts": _iso(),
        "level": "INFO",
        "service": "test-service",
        "trace_id": trace_id,
        "message": "hello",
    }]}

    api.post("/api/ingest/logs", json=payload)
    api.post("/api/ingest/logs", json=payload)

    trace = api.get(f"/api/ingest/traces/{trace_id}").json()
    assert len(trace["events"]) == 1


# --------------------------------------------------------------------------
# Metric samples
# --------------------------------------------------------------------------

def test_a_metric_sample_is_ingested_and_read_back(api):
    service = f"test-{uuid.uuid4().hex[:8]}"
    metric = "latency_ms"
    bucket = _iso(-60)

    api.post("/api/ingest/metrics", json={"samples": [{
        "service": service, "metric": metric, "bucket": bucket,
        "count": 10, "min": 1.0, "max": 9.0, "mean": 5.0, "p50": 5.0, "p95": 8.5,
    }]})

    series = api.get(f"/api/ingest/metrics/{service}/{metric}").json()
    assert series["points"] >= 1
    point = series["series"][-1]
    assert point["p50"] == pytest.approx(5.0)
    assert point["p95"] == pytest.approx(8.5)


def test_re_ingesting_a_metric_sample_updates_rather_than_duplicates(api):
    """Metric samples are keyed by (service, metric, bucket)."""
    service = f"test-{uuid.uuid4().hex[:8]}"
    metric = "latency_ms"
    bucket = _iso(-120)

    api.post("/api/ingest/metrics", json={"samples": [{
        "service": service, "metric": metric, "bucket": bucket, "count": 1, "p50": 1.0,
    }]})
    api.post("/api/ingest/metrics", json={"samples": [{
        "service": service, "metric": metric, "bucket": bucket, "count": 5, "p50": 3.0,
    }]})

    series = api.get(f"/api/ingest/metrics/{service}/{metric}").json()
    assert len(series["series"]) == 1
    point = series["series"][0]
    # PostgreSQL can return the same instant in the server's time zone.
    assert datetime.fromisoformat(point["bucket"].replace("Z", "+00:00")) == datetime.fromisoformat(bucket)
    assert point["count"] == 5
    assert point["p50"] == pytest.approx(3.0)


# --------------------------------------------------------------------------
# Cardinality
# --------------------------------------------------------------------------

def test_metric_samples_carry_no_request_level_labels(api):
    """A metric label must never contain a trace id or a request id.

    That is how a metrics backend is brought down by cardinality. The
    schema makes it impossible: `metric_samples` has no such column.
    """
    from nexus import db

    with db.connection() as conn:
        columns = db.fetch_all(
            conn,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'metric_samples'",
        )
    names = {c["column_name"] for c in columns}
    assert "trace_id" not in names
    assert "request_id" not in names
    assert names <= {
        "id", "service", "metric", "bucket", "count",
        "min", "max", "mean", "p50", "p95",
    }
