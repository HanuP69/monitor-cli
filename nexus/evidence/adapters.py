"""Evidence adapters for non-fixture pipelines.

These implement `EvidenceProvider` against HTTP endpoints (Prometheus,
Loki) instead of the fixture tables, so a deployment whose telemetry
lives in a real observability stack can feed the same engine without a
database in the loop.

Both are **feature-flagged**: they are only useful when the relevant
endpoint is configured, and they degrade to an empty contribution (plus a
warning) when it is not. The engine never learns which adapter produced
its evidence.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

import httpx

from .models import EvidenceItem
from .provider import EvidenceProvider

log = logging.getLogger(__name__)

__all__ = ["PrometheusEvidence", "LokiEvidence"]


class PrometheusEvidence:
    """Pull metric series from a Prometheus-compatible endpoint."""

    provenance = "prometheus"

    def __init__(self, base_url: str | None = None, *, timeout: float = 10.0) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.timeout = timeout

    def _query(self, promql: str, around: datetime) -> list[dict[str, Any]]:
        if not self.base_url:
            return []
        try:
            with httpx.Client(timeout=self.timeout) as client:
                response = client.get(
                    f"{self.base_url}/api/v1/query_range",
                    params={
                        "query": promql,
                        "start": (around - timedelta(minutes=5)).timestamp(),
                        "end": around.timestamp(),
                        "step": "15s",
                    },
                )
                response.raise_for_status()
                data = response.json()
        except Exception as exc:
            log.warning("prometheus query failed: %s", exc)
            return []
        if data.get("status") != "success":
            return []
        return (data.get("data") or {}).get("result", [])

    def collect_metrics(self, conn, pairs, around, lookbehind):
        items: list[EvidenceItem] = []
        for service, metric in pairs:
            if not service or not metric:
                continue
            # Convention: metric name is `{service}_{metric}` or just `{metric}`
            # labelled by `service`. We try the labelled form first.
            promql = f'{metric}{{service="{service}"}}'
            results = self._query(promql, around)
            if not results:
                promql = f"{service}_{metric}"
                results = self._query(promql, around)
            for series in results:
                values = [float(v[1]) for v in series.get("values", []) if v[1] not in (None, "NaN")]
                if not values:
                    continue
                items.append(EvidenceItem(
                    kind="metric",
                    component=service,
                    source=f"prometheus:{service}/{metric}",
                    observed_at=around,
                    observed_value=values[-1],
                    baseline_value=values[0] if len(values) > 1 else None,
                    unit="",
                    payload={"metric": metric, "points": len(values),
                             "series": [{"value": v} for v in values[-5:]]},
                ))
        return items

    def collect_traces(self, conn, services, around, *, wide=False):
        return []

    def collect_logs(self, conn, services, around, *, wide=False):
        return []


class LokiEvidence:
    """Pull log lines from a Loki endpoint."""

    provenance = "loki"

    def __init__(self, base_url: str | None = None, *, timeout: float = 10.0) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.timeout = timeout

    _SEVERITY = (
        (("fatal", "panic", "oom", "sigsegv"), 12.0),
        (("error", "exception", "crash"), 9.0),
        (("warn", "degraded"), 6.0),
        (("info",), 3.0),
    )

    def _severity(self, line: str) -> float:
        low = line.lower()
        for keywords, mag in self._SEVERITY:
            if any(k in low for k in keywords):
                return mag
        return 5.0

    def collect_metrics(self, conn, pairs, around, lookbehind):
        return []

    def collect_traces(self, conn, services, around, *, wide=False):
        return []

    def collect_logs(self, conn, services, around, *, wide=False):
        if not self.base_url:
            return []
        items: list[EvidenceItem] = []
        lookbehind = 600 if wide else 120
        start = int((around - __import__("datetime").timedelta(seconds=lookbehind)).timestamp() * 1e9)
        end = int(around.timestamp() * 1e9)
        for service in services or []:
            try:
                with httpx.Client(timeout=self.timeout) as client:
                    response = client.get(
                        f"{self.base_url}/loki/api/v1/query_range",
                        params={
                            "query": f'{{service="{service}"}}',
                            "start": start,
                            "end": end,
                            "limit": 50,
                        },
                    )
                    response.raise_for_status()
                    data = response.json()
            except Exception as exc:
                log.warning("loki query failed: %s", exc)
                continue
            for stream in (data.get("data") or {}).get("result", []):
                labels = stream.get("stream") or {}
                comp = labels.get("service", service)
                for _ts, line in stream.get("values", []):
                    items.append(EvidenceItem(
                        kind="log",
                        component=comp,
                        source=f"loki:{comp}",
                        observed_at=around,
                        detail=line,
                        payload={"message": line, "service": comp},
                    ))
        return items