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


def get_default_topology_provider(conn: Any | None = None) -> TopologyProvider:
    """The provider new code should use: the service registry.

    Kept as a function rather than a module-level singleton so that a test
    or a caller with its own connection can get a provider bound to it.
    """
    return RegistryTopology(conn=conn)
