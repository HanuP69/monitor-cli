"""Telemetry ingestion.

The ingest path for everything the workload emits: spans, structured log
events, and metric samples.

Three properties matter here, and each is enforced by the schema rather
than by application logic:

**Idempotency.** A span is keyed by `(trace_id, span_id)`, a log event by
its producer-assigned `event_id`, and a metric sample by
`(service, metric, bucket)`. Every write is therefore an upsert, so a
retried batch cannot duplicate a row. This is not a nicety: the whole
point of at-least-once delivery is that retries happen.

**Bounded labels.** A metric sample carries `service` and `metric` and
nothing else. No trace id, no request id, no url path with an embedded
identifier. Request-level detail lives in `spans` and `log_events`, which
are queryable by `trace_id` and are not aggregated into a high-cardinality
index. Putting request ids into metric labels is the standard way to
bring down a metrics backend (ADR 0007).

**No authentication requirement for the span path.** The exporters run
inside the workload, not as an operator. The endpoints are rate-limited by
the ingest path's own batching rather than by operator credentials; the
data they accept is telemetry, not authority. Nothing here can change
incident state — only `POST /api/incidents` can, and that requires a
session.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .. import db
from .serialize import jsonify

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ingest", tags=["telemetry"])

# A single batch is bounded so a runaway producer cannot exhaust memory.
MAX_BATCH = 2000


class SpanIn(BaseModel):
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    service: str
    name: str
    kind: str | None = None
    start_time: str
    duration_ms: float | None = None
    status_code: str | None = None
    status_message: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class LogEventIn(BaseModel):
    event_id: str
    ts: str
    level: str = "INFO"
    service: str
    trace_id: str | None = None
    span_id: str | None = None
    request_id: str | None = None
    event_code: str | None = None
    message: str = ""
    fields: dict[str, Any] = Field(default_factory=dict)


class MetricSampleIn(BaseModel):
    service: str
    metric: str
    bucket: str
    count: int = 1
    min: float | None = None
    max: float | None = None
    mean: float | None = None
    p50: float | None = None
    p95: float | None = None


class SpanBatch(BaseModel):
    spans: list[SpanIn] = Field(default_factory=list)


class LogBatch(BaseModel):
    events: list[LogEventIn] = Field(default_factory=list)


class MetricBatch(BaseModel):
    samples: list[MetricSampleIn] = Field(default_factory=list)


def _check_batch(batch: list) -> None:
    if len(batch) > MAX_BATCH:
        raise HTTPException(
            status_code=413,
            detail=f"batch too large ({len(batch)}); the limit is {MAX_BATCH}",
        )


# ---------------------------------------------------------------------------
# Spans
# ---------------------------------------------------------------------------

@router.post("/spans")
def ingest_spans(batch: SpanBatch) -> dict[str, Any]:
    """Ingest a batch of spans. Idempotent on `(trace_id, span_id)`."""
    _check_batch(batch.spans)
    if not batch.spans:
        return {"success": True, "accepted": 0, "duplicates": 0}

    import json

    with db.transaction() as conn:
        inserted = db.execute(
            conn,
            """
            INSERT INTO spans
                (trace_id, span_id, parent_span_id, service, name, kind,
                 start_time, duration_ms, status_code, status_message, attributes)
            SELECT * FROM unnest(
                %s::text[], %s::text[], %s::text[], %s::text[], %s::text[],
                %s::text[], %s::timestamptz[], %s::numeric[], %s::text[],
                %s::text[], %s::jsonb[]
            )
            ON CONFLICT (trace_id, span_id) DO UPDATE SET
                parent_span_id = EXCLUDED.parent_span_id,
                service        = EXCLUDED.service,
                name           = EXCLUDED.name,
                kind           = EXCLUDED.kind,
                start_time     = EXCLUDED.start_time,
                duration_ms    = EXCLUDED.duration_ms,
                status_code    = EXCLUDED.status_code,
                status_message = EXCLUDED.status_message,
                attributes     = EXCLUDED.attributes
            """,
            (
                [s.trace_id for s in batch.spans],
                [s.span_id for s in batch.spans],
                [s.parent_span_id for s in batch.spans],
                [s.service for s in batch.spans],
                [s.name for s in batch.spans],
                [s.kind for s in batch.spans],
                [s.start_time for s in batch.spans],
                [s.duration_ms for s in batch.spans],
                [s.status_code for s in batch.spans],
                [s.status_message for s in batch.spans],
                [json.dumps(s.attributes, default=str) for s in batch.spans],
            ),
        )

    return {"success": True, "accepted": inserted}


@router.get("/traces/{trace_id}")
def get_trace(trace_id: str) -> dict[str, Any]:
    """Return the span tree for one trace, plus any log events attached.

    This is the query behind request attribution: given a trace id, what
    did each service actually do, and in what order?
    """
    with db.connection() as conn:
        spans = db.fetch_all(
            conn,
            "SELECT trace_id, span_id, parent_span_id, service, name, kind, start_time, "
            "       duration_ms, status_code, status_message, attributes "
            "FROM spans WHERE trace_id = %s ORDER BY start_time ASC, span_id ASC",
            (trace_id,),
        )
        events = db.fetch_all(
            conn,
            "SELECT event_id, ts, level, service, span_id, request_id, event_code, "
            "       message, fields FROM log_events WHERE trace_id = %s ORDER BY ts ASC",
            (trace_id,),
        )

    return {
        "success": True,
        "trace_id": trace_id,
        "spans": [jsonify(dict(s)) for s in spans],
        "events": [jsonify(dict(e)) for e in events],
    }


# ---------------------------------------------------------------------------
# Log events
# ---------------------------------------------------------------------------

@router.post("/logs")
def ingest_logs(batch: LogBatch) -> dict[str, Any]:
    """Ingest a batch of structured log events. Idempotent on `event_id`."""
    _check_batch(batch.events)
    if not batch.events:
        return {"success": True, "accepted": 0}

    import json

    with db.transaction() as conn:
        inserted = db.execute(
            conn,
            """
            INSERT INTO log_events
                (event_id, ts, level, service, trace_id, span_id, request_id,
                 event_code, message, fields)
            SELECT * FROM unnest(
                %s::text[], %s::timestamptz[], %s::text[], %s::text[],
                %s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::jsonb[]
            )
            ON CONFLICT (event_id) DO NOTHING
            """,
            (
                [e.event_id for e in batch.events],
                [e.ts for e in batch.events],
                [e.level for e in batch.events],
                [e.service for e in batch.events],
                [e.trace_id for e in batch.events],
                [e.span_id for e in batch.events],
                [e.request_id for e in batch.events],
                [e.event_code for e in batch.events],
                [e.message for e in batch.events],
                [json.dumps(e.fields, default=str) for e in batch.events],
            ),
        )

    return {"success": True, "accepted": inserted}


# ---------------------------------------------------------------------------
# Metric samples
# ---------------------------------------------------------------------------

@router.post("/metrics")
def ingest_metrics(batch: MetricBatch) -> dict[str, Any]:
    """Ingest bucketed metric samples. Idempotent on (service, metric, bucket)."""
    _check_batch(batch.samples)
    if not batch.samples:
        return {"success": True, "accepted": 0}

    with db.transaction() as conn:
        inserted = db.execute(
            conn,
            """
            INSERT INTO metric_samples
                (service, metric, bucket, count, min, max, mean, p50, p95)
            SELECT * FROM unnest(
                %s::text[], %s::text[], %s::timestamptz[], %s::int[],
                %s::numeric[], %s::numeric[], %s::numeric[], %s::numeric[], %s::numeric[]
            )
            ON CONFLICT (service, metric, bucket) DO UPDATE SET
                count = EXCLUDED.count,
                min   = EXCLUDED.min,
                max   = EXCLUDED.max,
                mean  = EXCLUDED.mean,
                p50   = EXCLUDED.p50,
                p95   = EXCLUDED.p95
            """,
            (
                [s.service for s in batch.samples],
                [s.metric for s in batch.samples],
                [s.bucket for s in batch.samples],
                [s.count for s in batch.samples],
                [s.min for s in batch.samples],
                [s.max for s in batch.samples],
                [s.mean for s in batch.samples],
                [s.p50 for s in batch.samples],
                [s.p95 for s in batch.samples],
            ),
        )

    return {"success": True, "accepted": inserted}


@router.get("/metrics/{service}/{metric}")
def metric_series(service: str, metric: str, limit: int = 120) -> dict[str, Any]:
    """The durable metric series for one metric, oldest first.

    This is what a baseline is rebuilt from after a restart.
    """
    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT bucket, count, min, max, mean, p50, p95 FROM metric_samples "
            "WHERE service = %s AND metric = %s ORDER BY bucket DESC LIMIT %s",
            (service, metric, limit),
        )

    series = [jsonify(dict(r)) for r in reversed(rows)]
    return {
        "success": True,
        "service": service,
        "metric": metric,
        "points": len(series),
        "series": series,
    }


@router.get("/stats")
def telemetry_stats() -> dict[str, Any]:
    """How much telemetry we hold, and how much was dropped."""
    with db.connection() as conn:
        row = db.fetch_one(
            conn,
            """
            SELECT
                (SELECT count(*) FROM spans)                        AS spans,
                (SELECT count(DISTINCT trace_id) FROM spans)        AS traces,
                (SELECT count(*) FROM log_events)                   AS log_events,
                (SELECT count(*) FROM metric_samples)               AS metric_samples,
                (SELECT count(DISTINCT service) FROM spans)         AS instrumented_services
            """,
        )
    return {"success": True, "data": dict(row)}
