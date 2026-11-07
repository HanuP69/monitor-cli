"""The topology provider interface and its two current implementations.

## Why this exists

`nexus_core.engine.diagnose` already takes the topology as an argument and
reasons over it with no knowledge of any particular stack. Before this
module, the *source* of that argument was hardcoded in two places:
`nexus/bench.py` shipped a literal `DEFAULT_TOPOLOGY`, and
`nexus/investigation.py` queried the `services` table directly. Both worked
for the order/payment/inventory fixture stack and for nothing else.

A provider separates "what is the graph" from "how do we reason over it".
The engine keeps its signature; the providers swap underneath it.

## The contract

| method | returns |
| --- | --- |
| `get_topology()` | `{component: [dependencies]}` — exactly what `diagnose()` wants |
| `get_services()` | every component with its metadata |
| `get_service(id)` | one component, or `None` |

`provenance` is a short label (`REGISTRY`, `STATIC`, `OTEL`, ...) that is
printed with any result derived from the graph, so a number computed on a
fixture graph can never be mistaken for one computed on a live pipeline.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "ServiceMeta",
    "TopologyProvider",
    "StaticTopology",
    "RegistryTopology",
    "OTelTopology",
    "YAMLTopology",
    "get_default_topology_provider",
]


@dataclass
class ServiceMeta:
    """One component in the graph."""

    id: str
    name: str = ""
    type: str = "service"
    status: str = "HEALTHY"
    dependencies: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.name:
            self.name = self.id


@runtime_checkable
class TopologyProvider(Protocol):
    """Anything that can describe a pipeline's shape."""

    provenance: str

    def get_topology(self) -> dict[str, list[str]]:
        """The dependency graph: `{component: [components it depends on]}`."""
        ...

    def get_services(self) -> list[ServiceMeta]:
        """Every component the provider knows about."""
        ...

    def get_service(self, service_id: str) -> ServiceMeta | None:
        """One component, or `None` if the provider does not know it."""
        ...


class StaticTopology:
    """A topology supplied by the caller.

    This is what tests and the synthetic benchmark use. It is deliberately
    dumb: no database, no discovery. It exists so that a graph can be
    passed around without pretending it came from a live registry.
    """

    provenance = "STATIC"

    def __init__(
        self,
        topology: dict[str, list[str]],
        services: list[ServiceMeta] | None = None,
        *,
        provenance: str = "STATIC",
    ) -> None:
        self.provenance = provenance
        self._topology = {node: list(deps) for node, deps in topology.items()}
        if services is not None:
            self._services = {s.id: s for s in services}
        else:
            self._services = {
                node: ServiceMeta(id=node, dependencies=list(deps))
                for node, deps in self._topology.items()
            }

    def get_topology(self) -> dict[str, list[str]]:
        return {node: list(deps) for node, deps in self._topology.items()}

    def get_services(self) -> list[ServiceMeta]:
        return list(self._services.values())

    def get_service(self, service_id: str) -> ServiceMeta | None:
        return self._services.get(service_id)


class RegistryTopology:
    """The service registry (`services` table), the product source of truth.

    ADR 0001 makes PostgreSQL the single source of truth, and the registry
    is where the dependency graph lives. This provider reads it.

    A caller that already holds a database connection (the investigation
    collector does) may pass it in, so the graph is read in the same
    transaction as the rest of the evidence. Otherwise the provider opens
    its own short-lived connection.
    """

    provenance = "REGISTRY"

    def __init__(self, conn: Any | None = None) -> None:
        self._conn = conn

    def _rows(self) -> list[dict[str, Any]]:
        from .. import db

        query = "SELECT id, name, type, status, dependencies FROM services"
        if self._conn is not None:
            return db.fetch_all(self._conn, query)
        with db.connection() as conn:
            return db.fetch_all(conn, query)

    def get_services(self) -> list[ServiceMeta]:
        return [
            ServiceMeta(
                id=row["id"],
                name=row["name"] or row["id"],
                type=row["type"] or "service",
                status=row["status"] or "HEALTHY",
                dependencies=list(row["dependencies"] or []),
            )
            for row in self._rows()
        ]

    def get_service(self, service_id: str) -> ServiceMeta | None:
        for service in self.get_services():
            if service.id == service_id:
                return service
        return None

    def get_topology(self) -> dict[str, list[str]]:
        return {service.id: list(service.dependencies) for service in self.get_services()}


class OTelTopology:
    """A topology inferred from OpenTelemetry spans.

    The dependency graph of a running system is already recorded in its
    traces: when a span in service A has a parent span in service B, A
    depends on B. This provider reads the `spans` table and rebuilds that
    graph, so a pipeline can be onboarded by pointing NEXUS at its OTel
    endpoint and pressing go.

    ## Design choices (and why)

    * **Edges only, no metadata.** OTel tells us *who calls whom*, not
      what a service is called or where it listens. Metadata (name, type,
      container, endpoints) comes from `merge_provider` — the registry, or
      a YAML file. OTel supplies the shape; the registry supplies the
      substance.
    * **Recent window.** Only spans newer than `since` (default: 7 days)
      contribute, so a dependency removed months ago stops being one.
    * **Minimum edge count.** An edge seen once might be an experiment or a
      one-off call. `min_edge_count` (default 1) filters noise; raise it
      on busy systems.
    * **Cached.** Rebuilding on every call is expensive; the result is
      cached for `cache_ttl_seconds` (default 300).
    * **Graceful degradation.** If the `spans` table is empty or missing,
      the provider returns `merge_provider`'s topology (or an empty graph)
      instead of raising — a fresh deployment with no traffic yet still
      boots.
    """

    provenance = "OTEL"

    def __init__(
        self,
        conn: Any | None = None,
        *,
        merge_provider: TopologyProvider | None = None,
        since_days: int = 7,
        min_edge_count: int = 1,
        cache_ttl_seconds: int = 300,
    ) -> None:
        self._conn = conn
        self._merge = merge_provider
        self._since_days = since_days
        self._min_edge_count = min_edge_count
        self._cache_ttl = cache_ttl_seconds
        self._cache: dict[str, list[str]] | None = None
        self._cache_at: float | None = None
        self._services_cache: list[ServiceMeta] | None = None

    def _rows(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        from .. import db
        from datetime import datetime, timedelta, timezone

        query_spans = (
            "SELECT trace_id, span_id, parent_span_id, service, start_time "
            "FROM spans WHERE start_time >= %s"
        )
        since = datetime.now(timezone.utc) - timedelta(days=self._since_days)

        def _fetch(conn):
            parents = db.fetch_all(conn, query_spans, (since,))
            all_spans = db.fetch_all(conn, "SELECT trace_id, span_id, service FROM spans")
            return parents, all_spans

        try:
            if self._conn is not None:
                return _fetch(self._conn)
            with db.connection() as conn:
                return _fetch(conn)
        except Exception:
            # No database, no spans table, or no connectivity: degrade.
            return [], []

    def _build(self) -> dict[str, list[str]]:
        import time as _time

        now = _time.monotonic()
        if self._cache is not None and self._cache_at is not None and (now - self._cache_at) < self._cache_ttl:
            return {k: list(v) for k, v in self._cache.items()}

        parents, all_spans = self._rows()

        # Map (trace_id, span_id) -> service, so a parent_span_id can be
        # resolved to the service that owns it.
        parent_service: dict[tuple[str, str], str] = {}
        for row in all_spans:
            parent_service[(row["trace_id"], row["span_id"])] = row["service"]

        from collections import Counter, defaultdict

        edge_counts: Counter[tuple[str, str]] = Counter()
        services: set[str] = set()
        for row in parents:
            child = row["service"]
            services.add(child)
            parent = parent_service.get((row["trace_id"], row["parent_span_id"]))
            if parent is None or parent == child:
                continue
            edge_counts[(child, parent)] += 1
            services.add(parent)

        edges: defaultdict[str, set[str]] = defaultdict(set)
        for (child, parent), count in edge_counts.items():
            if count >= self._min_edge_count:
                edges[child].add(parent)

        # Start from the merged base (registry/YAML) so metadata and any
        # edges OTel did not observe survive.
        base: dict[str, list[str]] = {}
        if self._merge is not None:
            base = self._merge.get_topology()
        topology: dict[str, list[str]] = {node: list(deps) for node, deps in base.items()}
        for service in services:
            topology.setdefault(service, [])
        for child, parents in edges.items():
            topology.setdefault(child, [])
            for parent in parents:
                if parent not in topology[child]:
                    topology[child].append(parent)
                topology.setdefault(parent, [])

        self._cache = {k: list(v) for k, v in topology.items()}
        self._cache_at = now
        self._services_cache = None
        return {k: list(v) for k, v in topology.items()}

    def get_topology(self) -> dict[str, list[str]]:
        return self._build()

    def get_services(self) -> list[ServiceMeta]:
        if self._services_cache is not None:
            return list(self._services_cache)

        topology = self.get_topology()
        base_services: dict[str, ServiceMeta] = {}
        if self._merge is not None:
            for s in self._merge.get_services():
                base_services[s.id] = s

        services: list[ServiceMeta] = []
        for node in sorted(topology):
            meta = base_services.get(node)
            if meta is not None:
                # Keep the discovered edges even when merging.
                meta = ServiceMeta(
                    id=meta.id,
                    name=meta.name,
                    type=meta.type,
                    status=meta.status,
                    dependencies=list(topology.get(node, [])),
                )
            else:
                meta = ServiceMeta(id=node, dependencies=list(topology.get(node, [])))
            services.append(meta)
        self._services_cache = services
        return list(services)

    def get_service(self, service_id: str) -> ServiceMeta | None:
        for service in self.get_services():
            if service.id == service_id:
                return service
        return None

    def invalidate(self) -> None:
        """Drop the cached graph so the next call rebuilds it."""
        self._cache = None
        self._cache_at = None
        self._services_cache = None


class YAMLTopology:
    """A topology supplied as YAML or JSON.

    The simplest onboarding path for a pipeline that already has a
    dependency file: paste it, validate it, run. No database required, no
    discovery needed. Useful for CI, for air-gapped deployments, and for
    reproducing a published benchmark's graph exactly.
    """

    provenance = "YAML"

    def __init__(self, source: Any) -> None:
        if isinstance(source, dict):
            data = source
        elif isinstance(source, (str, bytes)):
            text = source.decode() if isinstance(source, bytes) else source
            text = text.strip()
            if not text:
                data = {}
            elif text.startswith("{") or text.startswith("["):
                import json

                data = json.loads(text)
            else:
                import yaml

                data = yaml.safe_load(text) or {}
        else:
            # A path-like object.
            from pathlib import Path

            path = Path(source)
            text = path.read_text(encoding="utf-8")
            if path.suffix.lower() in {".json"}:
                import json

                data = json.loads(text)
            else:
                import yaml

                data = yaml.safe_load(text) or {}

        if not isinstance(data, dict):
            raise ValueError("a topology must be a mapping of service -> [dependencies]")

        topology: dict[str, list[str]] = {}
        for node, deps in data.items():
            if not isinstance(node, str):
                raise ValueError(f"service name must be a string, got {node!r}")
            if deps is None:
                deps = []
            if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
                raise ValueError(f"dependencies of {node!r} must be a list of strings")
            topology[node] = list(deps)

        self._topology = topology
        self._services = {
            node: ServiceMeta(id=node, dependencies=list(deps))
            for node, deps in topology.items()
        }

    def get_topology(self) -> dict[str, list[str]]:
        return {node: list(deps) for node, deps in self._topology.items()}

    def get_services(self) -> list[ServiceMeta]:
        return list(self._services.values())

    def get_service(self, service_id: str) -> ServiceMeta | None:
        return self._services.get(service_id)


def get_default_topology_provider(conn: Any | None = None) -> TopologyProvider:
    """The provider new code should use: the service registry.

    Kept as a function rather than a module-level singleton so that a test
    or a caller with its own connection can get a provider bound to it.
    """
    return RegistryTopology(conn=conn)
