"""Evidence collection.

Given an incident, gather the evidence that bears on it. The collection is
**deterministic** — it reads what happened — and it is deliberately
separate from the reasoning, which is probabilistic.

Separating them matters for two reasons. The reasoning can be evaluated
without an incident (ADR 0006), and the evidence can be audited without
trusting the reasoning.

## What is collected

| Kind | Source | What it establishes |
| --- | --- | --- |
| `metric` | the symptoms recorded when the incident was raised | what was breached, by how much, against what baseline |
| `metric` | `metric_samples` (the durable series) | whether the signal was rising, flat, or spiked |
| `dependency` | the service registry | which components could have caused this one to fail |
| `trace` | `spans` | which requests were running through the affected component, and how long they took |

The trace evidence is what makes request-level attribution possible even
before the attribution engine exists: the collector looks at the spans
belonging to the affected component in the window around the incident and
reports the slowest ones. Those are the *candidate* trigger requests.

## Rounds

The collector supports a **wider** second round: a longer lookback and a
larger trace budget. That is what the workflow's "the evidence is
ambiguous, gather more" branch uses.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db
from .evidence.models import Collected, EvidenceItem
from .evidence.provider import EvidenceProvider
from .topology import RegistryTopology, TopologyProvider

log = logging.getLogger(__name__)

# How far back from the incident to look for evidence. A request that
# triggered a failure happened *before* the failure was noticed, so the
# window is asymmetric.
LOOKBEHIND_SECONDS = 120
LOOKAHEAD_SECONDS = 30

# A wider net, for the second round.
WIDE_LOOKBEHIND_SECONDS = 600
WIDE_LOOKAHEAD_SECONDS = 120

# How many trace spans to report as candidate trigger requests.
MAX_TRACE_EVIDENCE = 5
MAX_TRACE_EVIDENCE_WIDE = 20


# `EvidenceItem` and `Collected` are defined in `nexus.evidence.models` and
# imported above. They are re-exported here so that existing imports
# (`from nexus.investigation import EvidenceItem`) keep working, and so the
# evidence-provider interface and the collector share one shape.


def _as_datetime(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Collectors
# ---------------------------------------------------------------------------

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
            component=str(payload.get("service") or row["source"].removeprefix("symptom:")),
            source=row["source"],
            observed_at=_as_datetime(row["observed_at"]),
            observed_value=float(row["observed_value"]) if row["observed_value"] is not None else None,
            baseline_value=float(row["baseline_value"]) if row["baseline_value"] is not None else None,
            unit=row["unit"],
            payload=payload,
        ))
    return items


def collect_topology_evidence(provider: TopologyProvider, service: str) -> list[EvidenceItem]:
    """The components that could have caused this one to fail.

    A service fails because something it depends on failed. The *shape* of
    the graph comes from a `TopologyProvider` — the registry by default
    (ADR 0001), but equally an OpenTelemetry-inferred graph or a supplied
    file. This function turns that graph into evidence; it does not decide
    where the graph came from.
    """
    focal = provider.get_service(service)
    if focal is None:
        return []

    now = datetime.now(timezone.utc)
    source_prefix = provider.provenance.lower()
    items = [EvidenceItem(
        kind="dependency",
        component=focal.id,
        source=f"{source_prefix}:{focal.id}",
        observed_at=now,
        payload={
            "node": focal.id,
            "name": focal.name,
            "type": focal.type,
            "status": focal.status,
            "dependencies": list(focal.dependencies),
        },
    )]

    for dependency in focal.dependencies:
        dep = provider.get_service(dependency)
        if dep is None:
            continue
        items.append(EvidenceItem(
            kind="dependency",
            component=dep.id,
            source=f"{source_prefix}:{dep.id}",
            observed_at=now,
            payload={
                "node": dep.id,
                "name": dep.name,
                "type": dep.type,
                "status": dep.status,
                "dependencies": list(dep.dependencies),
                "relation": "downstream_of:" + focal.id,
            },
        ))
    return items


def collect_metric_series_evidence(conn, pairs: list[tuple[str, str]],
                                    around: datetime,
                                    lookbehind: int = LOOKBEHIND_SECONDS) -> list[EvidenceItem]:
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
    window_start = around - timedelta(seconds=lookbehind)
    seen: set[tuple[str, str]] = set()

    for service, metric in pairs:
        if not service or not metric or (service, metric) in seen:
            continue
        seen.add((service, metric))

        rows = db.fetch_all(
            conn,
            "SELECT bucket, count, min, max, mean, p50, p95 FROM metric_samples "
            "WHERE service = %s AND metric = %s AND bucket >= %s "
            "ORDER BY bucket DESC LIMIT 60",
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
                "trend": trend(values),
                "lookback_seconds": lookbehind,
            },
        ))
    return items


def trend(values: list[float]) -> str:
    """A coarse description of the direction of a series."""
    if len(values) < 2:
        return "unknown"
    third = max(1, len(values) // 3)
    first = sum(values[:third]) / third
    last = sum(values[-third:]) / third
    if first == 0:
        return "flat" if last == 0 else "rising"
    change = (last - first) / abs(first)
    if change > 0.25:
        return "rising"
    if change < -0.25:
        return "falling"
    return "flat"


def collect_trace_evidence(conn, services: list[str], around: datetime,
                           wide: bool = False) -> list[EvidenceItem]:
    """The requests that were running through the affected component.

    These are the *candidate trigger requests*. A request that took
    unusually long through the failing component is the best available
    evidence of what caused it — but it is a candidate, not a conclusion.
    The first request correlated with a failure is not automatically the
    cause: it may have exposed a bottleneck that already existed.
    """
    if not services:
        return []

    lookbehind = WIDE_LOOKBEHIND_SECONDS if wide else LOOKBEHIND_SECONDS
    lookahead = WIDE_LOOKAHEAD_SECONDS if wide else LOOKAHEAD_SECONDS
    limit = MAX_TRACE_EVIDENCE_WIDE if wide else MAX_TRACE_EVIDENCE

    window_start = around - timedelta(seconds=lookbehind)
    window_end = around + timedelta(seconds=lookahead)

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
        (services, window_start, window_end, limit),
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
# The fixture evidence provider
# ---------------------------------------------------------------------------

class FixtureEvidenceProvider:
    """The fixture stack's evidence provider.

    Reads metrics from `metric_samples` and traces from `spans` — the
    tables the workload fixtures write. Logs are not collected from a
    table; they arrive with the incident. A production deployment swaps
    this for `PrometheusEvidence` / `LokiEvidence`.
    """

    provenance = "fixture"

    def collect_metrics(
        self,
        conn,
        pairs,
        around: datetime,
        lookbehind: int,
    ) -> list[EvidenceItem]:
        return collect_metric_series_evidence(conn, list(pairs), around, lookbehind)

    def collect_traces(
        self,
        conn,
        services,
        around: datetime,
        *,
        wide: bool = False,
    ) -> list[EvidenceItem]:
        return collect_trace_evidence(conn, list(services), around, wide=wide)

    def collect_logs(
        self,
        conn,
        services,
        around: datetime,
        *,
        wide: bool = False,
    ) -> list[EvidenceItem]:
        return []


# ---------------------------------------------------------------------------
# One collection round
# ---------------------------------------------------------------------------

def collect(
    incident: dict[str, Any],
    *,
    wider: bool = False,
    round_number: int = 1,
    topology_provider: TopologyProvider | None = None,
    evidence_provider: EvidenceProvider | None = None,
) -> Collected:
    """Gather one round of evidence for an incident.

    Both the topology source and the evidence source are injectable. When
    they are not given, the service registry and the fixture tables are
    used — the local default. Passing a different pair is all that is
    required to point the collector at another pipeline.
    """
    incident_id = incident["id"]
    service = incident["service"]
    detected_at = _as_datetime(incident.get("detected_at"))

    result = Collected(
        incident_id=incident_id,
        service=service,
        detected_at=detected_at,
        round=round_number,
    )

    with db.connection() as conn:
        topology = topology_provider or RegistryTopology(conn)
        evidence_source = evidence_provider or FixtureEvidenceProvider()

        result.symptoms.extend(collect_symptom_evidence(conn, incident_id))
        result.evidence.extend(collect_topology_evidence(topology, service))

        # A symptom's metric usually belongs to a different service from the
        # one that reported it: `redis_latency` belongs to redis, not to the
        # payment service that surfaced it.
        result.metric_pairs = sorted({
            (
                str(item.payload.get("service") or item.payload.get("target") or service),
                str(item.payload.get("metric")),
            )
            for item in result.symptoms
            if item.kind == "metric" and item.payload.get("metric")
        })

        lookbehind = WIDE_LOOKBEHIND_SECONDS if wider else LOOKBEHIND_SECONDS
        result.evidence.extend(
            evidence_source.collect_metrics(conn, result.metric_pairs, detected_at, lookbehind)
        )

        # The affected component and everything it depends on: the failure
        # may be downstream of the component that reported it.
        affected = {service}
        for item in result.evidence:
            if item.kind == "dependency":
                for dependency in item.payload.get("dependencies", []) or []:
                    affected.add(dependency)
        result.affected = sorted(affected)

        result.evidence.extend(
            evidence_source.collect_traces(conn, result.affected, detected_at, wide=wider)
        )
        result.evidence.extend(
            evidence_source.collect_logs(conn, result.affected, detected_at, wide=wider)
        )

        # The graph itself comes from the provider, not from a file. A
        # topology read from a file would be a second, divergent copy.
        for item in result.evidence:
            if item.kind != "dependency":
                continue
            node = item.payload.get("node")
            if not node:
                continue
            result.topology.setdefault(node, [])
            for dependency in item.payload.get("dependencies", []) or []:
                if dependency not in result.topology[node]:
                    result.topology[node].append(dependency)

    return result
