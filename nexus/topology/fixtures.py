"""The demo fixture topology.

This is the graph the compose stack seeds into the service registry and the
graph the synthetic benchmark generates scenarios on. It is **not** a
discovery result and it is **not** a claim about any real pipeline: it is a
fixture, labelled as such.

It lived inside `nexus/bench.py` as `DEFAULT_TOPOLOGY`, which made a demo
fixture look like a product default. It is here so that the only place a
hardcoded graph appears is a module whose name says so.
"""

from __future__ import annotations

FIXTURE_TOPOLOGY: dict[str, list[str]] = {
    "gateway": ["order-service"],
    "order-service": ["payment-service", "inventory-service"],
    "payment-service": ["redis", "postgres"],
    "inventory-service": ["postgres"],
    "redis": [],
    "postgres": [],
}

__all__ = ["FIXTURE_TOPOLOGY"]
