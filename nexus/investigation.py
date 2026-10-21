"""The investigation.

Given an incident, collect evidence, run the diagnosis over it, and return a
result that can be persisted with full provenance.

The separation matters: **collecting evidence** and **reasoning over it**
are different jobs, and only the second one is probabilistic. The collector
is deterministic — it reads what happened. The engine is the part that
assigns a probability to a cause.

## What evidence is available

| Kind | Source | What it establishes |
| --- | --- | --- |
| `metric` | the symptoms recorded when the incident was raised | what was breached, by how much, against what baseline |
| `metric` | `metric_samples` (the durable series) | whether the signal was rising, flat, or spiked |
| `dependency` | the service registry | which components could have caused this one to fail |
| `trace` | `spans` | which requests were running through the affected component, and how long they took |

The trace evidence is what makes request-level attribution possible even
before the attribution engine exists: the investigator looks at the spans
belonging to the affected component in the window around the incident and
reports the slowest ones. Those are the candidate trigger requests.

## What it deliberately does not do

It does not claim causation. The engine produces a *ranked hypothesis with
a probability*, and the workflow decides what to do about the gap between
the top two hypotheses. That decision belongs to Phase 4's workflow, not
here.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db

log = logging.getLogger(__name__)

# How far back from the incident to look for evidence. A request that
# triggered a failure happened *before* the failure was noticed, so the
# window is asymmetric.
LOOKBEHIND_SECONDS = 120
LOOKAHEAD_SECONDS = 30

# How many trace spans to report as candidate trigger requests.
MAX_TRACE_EVIDENCE = 5


@dataclass
class EvidenceItem:
    """One observation, with enough provenance to be audited."""

    kind: str
    source: str
    observed_at: datetime
    payload: dict[str, Any] = field(default_factory=dict)
    observed_value: float | None = None
    baseline_value: float | None = None
    unit: str | None = None

    def as_row(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "source": self.source,
            "observed_at": self.observed_at,
            "observed_value": self.observed_value,
            "baseline_value": self.baseline_value,
            "unit": self.unit,
            "payload": self.payload,
        }


@dataclass
class InvestigationResult:
    incident_id: str
    method: str
    root_cause: str | None = None
    confidence: float | None = None
    candidates: dict[str, float] = field(default_factory=dict)
    hypothesis_space: list[str] = field(default_factory=list)
    priors: dict[str, float] = field(default_factory=dict)
    abstained: bool = False
    abstain_reason: str | None = None
    margin: float | None = None
    explanation: str = ""
    # Evidence that was *gathered* by this investigation. Persisted.
    evidence: list[EvidenceItem] = field(default_factory=list)
    # Evidence that was *already on the incident* and fed the diagnosis.
    # Not persisted — re-writing it would duplicate the rows, and the
    # investigation would then read its own output back as input.
    input_evidence: list[EvidenceItem] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def all_evidence(self) -> list[EvidenceItem]:
        return self.input_evidence + self.evidence

    def as_dict(self) -> dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "method": self.method,
            "root_cause": self.root_cause,
            "confidence": self.confidence,
            "candidates": self.candidates,
            "hypothesis_space": self.hypothesis_space,
            "priors": self.priors,
            "abstained": self.abstained,
            "abstain_reason": self.abstain_reason,
            "margin": self.margin,
            "explanation": self.explanation,
            "evidence": [item.as_row() for item in self.all_evidence],
            "errors": self.errors,
        }


# ---------------------------------------------------------------------------
# Evidence collectors
# ---------------------------------------------------------------------------

def _as_datetime(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def collect_symptom_evidence(conn, incident_id: str) -> list[EvidenceItem]:
    """The symptoms recorded when the incident was raised.

    Only the rows the *incident creation* path wrote are collected. The
    investigation's own evidence lives in the same table, and reading that
    back would make the investigation consume its own output.
    """
    rows = db.fetch_all(
        conn,
        "SELECT kind, source, observed_at, observed_value, baseline_value, unit, payload "
        "FROM evidence WHERE incident_id = %s AND source LIKE 'symptom:%%' ORDER BY id ASC",
        (incident_id,),
    )

    items = []
    for row in rows:
        payload = row["payload"]
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = {"raw": payload}
        items.append(EvidenceItem(
            kind=row["kind"],
            source=row["source"],
            observed_at=_as_datetime(row["observed_at"]),
            observed_value=float(row["observed_value"]) if row["observed_value"] is not None else None,
            baseline_value=float(row["baseline_value"]) if row["baseline_value"] is not None else None,
            unit=row["unit"],
            payload=payload,
        ))
    return items


def collect_topology_evidence(conn, service: str) -> list[EvidenceItem]:
    """The components that could have caused this one to fail.

    A service fails because something it depends on failed. The registry is
    the topology source of truth (ADR 0001), so the dependency evidence
    comes from the database and not from a hardcoded graph.
    """
    rows = db.fetch_all(
        conn,
        "SELECT id, name, type, status, dependencies FROM services WHERE id = %s",
        (service,),
    )
    if not rows:
        return []

    row = rows[0]
    now = datetime.now(timezone.utc)
    items = [EvidenceItem(
        kind="dependency",
        source=f"registry:{row['id']}",
        observed_at=now,
        payload={
            "node": row["id"],
            "name": row["name"],
            "type": row["type"],
            "status": row["status"],
            "dependencies": list(row["dependencies"] or []),
        },
    )]

    for dependency in row["dependencies"] or []:
        dep = db.fetch_one(
            conn,
            "SELECT id, name, type, status, dependencies FROM services WHERE id = %s",
            (dependency,),
        )
        if not dep:
            continue
        items.append(EvidenceItem(
            kind="dependency",
            source=f"registry:{dep['id']}",
            observed_at=now,
            payload={
                "node": dep["id"],
                "name": dep["name"],
                "type": dep["type"],
                "status": dep["status"],
                "dependencies": list(dep["dependencies"] or []),
                "relation": "downstream_of:" + row["id"],
            },
        ))
    return items


def collect_metric_series_evidence(conn, pairs: list[tuple[str, str]],
                                    around: datetime) -> list[EvidenceItem]:
    """The durable metric series around the incident.

    This is what distinguishes "the signal moved" from "one sample was
    odd": a series that was already rising before the incident is a
    different failure from a series that jumped.

    The pairs are `(service, metric)`. A symptom's metric usually belongs
    to a *different* service from the one that reported it — `redis_latency`
    belongs to redis, not to the payment service that surfaced it — so the
    series is looked up under the service the metric actually belongs to.
    """
    items: list[EvidenceItem] = []
    window_start = around - timedelta(seconds=LOOKBEHIND_SECONDS)
    seen: set[tuple[str, str]] = set()

    for service, metric in pairs:
        if not service or not metric or (service, metric) in seen:
            continue
        seen.add((service, metric))

        rows = db.fetch_all(
            conn,
            "SELECT bucket, count, min, max, mean, p50, p95 FROM metric_samples "
            "WHERE service = %s AND metric = %s AND bucket >= %s "
            "ORDER BY bucket DESC LIMIT 30",
            (service, metric, window_start),
        )
        if not rows:
            continue

        ordered = list(reversed(rows))
        values = [float(r["p50"]) for r in ordered if r["p50"] is not None]
        if not values:
            continue

        items.append(EvidenceItem(
            kind="metric",
            source=f"metric_samples:{service}/{metric}",
            observed_at=_as_datetime(ordered[-1]["bucket"]),
            observed_value=values[-1],
            baseline_value=values[0] if len(values) > 1 else None,
            unit="ms",
            payload={
                "metric": metric,
                "points": len(ordered),
                "series": [
                    {
                        "bucket": str(r["bucket"]),
                        "p50": float(r["p50"]) if r["p50"] is not None else None,
                        "p95": float(r["p95"]) if r["p95"] is not None else None,
                        "max": float(r["max"]) if r["max"] is not None else None,
                    }
                    for r in ordered
                ],
                "trend": _trend(values),
                "window_seconds": LOOKBEHIND_SECONDS,
            },
        ))
    return items


def _trend(values: list[float]) -> str:
    """A coarse description of the direction of a series."""
    if len(values) < 2:
        return "unknown"
    first = sum(values[: max(1, len(values) // 3)]) / max(1, len(values) // 3)
    last = sum(values[-max(1, len(values) // 3):]) / max(1, len(values) // 3)
    if last == 0:
        return "flat"
    change = (last - first) / abs(first) if first else 0.0
    if change > 0.25:
        return "rising"
    if change < -0.25:
        return "falling"
    return "flat"


def collect_trace_evidence(conn, services: list[str], around: datetime) -> list[EvidenceItem]:
    """The requests that were running through the affected component.

    These are the *candidate trigger requests*. A request that took
    unusually long through the failing component is the best available
    evidence of what caused it — but it is a candidate, not a conclusion.
    The first request correlated with a failure is not automatically the
    cause: it may have exposed a bottleneck that already existed.
    """
    if not services:
        return []

    window_start = around - timedelta(seconds=LOOKBEHIND_SECONDS)
    window_end = around + timedelta(seconds=LOOKAHEAD_SECONDS)

    rows = db.fetch_all(
        conn,
        """
        SELECT trace_id, span_id, parent_span_id, service, name, start_time,
               duration_ms, status_code, attributes
          FROM spans
         WHERE service = ANY(%s)
           AND start_time >= %s
           AND start_time <= %s
         ORDER BY duration_ms DESC NULLS LAST
         LIMIT %s
        """,
        (services, window_start, window_end, MAX_TRACE_EVIDENCE),
    )

    items = []
    for row in rows:
        attributes = row["attributes"]
        if isinstance(attributes, str):
            try:
                attributes = json.loads(attributes)
            except json.JSONDecodeError:
                attributes = {}
        items.append(EvidenceItem(
            kind="trace",
            source=f"otel:{row['service']}",
            observed_at=_as_datetime(row["start_time"]),
            observed_value=float(row["duration_ms"]) if row["duration_ms"] is not None else None,
            unit="ms",
            payload={
                "trace_id": row["trace_id"],
                "span_id": row["span_id"],
                "parent_span_id": row["parent_span_id"],
                "service": row["service"],
                "name": row["name"],
                "status_code": row["status_code"],
                "attributes": attributes,
                "role": "candidate_trigger_request",
            },
        ))
    return items


# ---------------------------------------------------------------------------
# The investigation
# ---------------------------------------------------------------------------

def investigate(incident: dict[str, Any]) -> InvestigationResult:
    """Investigate one incident.

    `incident` is the incident row. The result carries the evidence that
    was gathered *and* the conclusion, so the two can be persisted
    together and the reasoning can be audited later.
    """
    from . import diagnosis

    incident_id = incident["id"]
    service = incident["service"]
    detected_at = _as_datetime(incident.get("detected_at"))

    result = InvestigationResult(incident_id=incident_id, method="topology_weighted_evidence")

    with db.connection() as conn:
        result.input_evidence.extend(collect_symptom_evidence(conn, incident_id))
        result.evidence.extend(collect_topology_evidence(conn, service))

        # A symptom's metric usually belongs to a different service from the
        # one that reported it: `redis_latency` belongs to redis, not to the
        # payment service that surfaced it.
        metric_pairs = sorted({
            (
                str(item.payload.get("service") or item.payload.get("target") or service),
                str(item.payload.get("metric")),
            )
            for item in result.input_evidence
            if item.kind == "metric" and item.payload.get("metric")
        })
        result.evidence.extend(collect_metric_series_evidence(conn, metric_pairs, detected_at))

        # The affected component and everything it depends on: the failure
        # may be downstream of the component that reported it.
        affected = {service}
        for item in result.evidence:
            if item.kind == "dependency":
                for dependency in item.payload.get("dependencies", []) or []:
                    affected.add(dependency)
        result.evidence.extend(collect_trace_evidence(conn, sorted(affected), detected_at))

    # --- the reasoning ----------------------------------------------------
    # The topology comes from the service registry, which is the source of
    # truth (ADR 0001). A topology read from a file would be a second,
    # divergent copy of the same graph.
    topology: dict[str, list[str]] = {}
    for item in result.evidence:
        if item.kind == "dependency":
            node = item.payload.get("node")
            if node:
                topology.setdefault(node, [])
                for dependency in item.payload.get("dependencies", []) or []:
                    if dependency not in topology[node]:
                        topology[node].append(dependency)

    symptoms = [
        {
            "service": item.payload.get("service") or item.payload.get("target") or service,
            "metric": item.payload.get("metric", "unknown"),
            "value": item.observed_value,
            "baseline": item.baseline_value,
            "zScore": item.payload.get("zScore", 0.0),
            "error": item.payload.get("error"),
        }
        for item in result.input_evidence
        if item.kind == "metric" and item.payload.get("metric")
    ]

    logs = [
        str(item.payload.get("message", ""))
        for item in result.evidence
        if item.kind == "log"
    ]

    try:
        verdict = diagnosis.diagnose(
            service=service,
            symptoms=symptoms,
            logs=logs,
            topology=topology,
        )
    except Exception as exc:
        result.abstained = True
        result.abstain_reason = f"the diagnosis engine failed: {exc}"
        result.errors.append(str(exc))
        return result

    result.method = verdict.get("method", result.method)
    result.root_cause = verdict.get("rootCause")
    result.confidence = verdict.get("confidence")
    result.candidates = verdict.get("candidates", {}) or {}
    result.hypothesis_space = sorted(result.candidates.keys())
    result.margin = _margin(result.candidates)

    if result.root_cause:
        result.explanation = (
            f"{result.root_cause} ranked first over {len(result.candidates)} candidates "
            f"with confidence {result.confidence:.3f}"
            if result.confidence is not None
            else f"{result.root_cause} ranked first over {len(result.candidates)} candidates"
        )
    else:
        result.abstained = True
        result.abstain_reason = "the engine returned no root cause"

    return result


def _margin(candidates: dict[str, float]) -> float | None:
    """The gap between the top two hypotheses.

    A small margin means the evidence does not separate the candidates,
    which is the condition for abstention in Phase 4's workflow.
    """
    if len(candidates) < 2:
        return None
    ordered = sorted(candidates.values(), reverse=True)
    return round(ordered[0] - ordered[1], 6)
