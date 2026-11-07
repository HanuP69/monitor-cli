"""Topology providers.

The diagnosis engine (`nexus_core.engine.diagnose`) takes a plain
``dict[str, list[str]]`` and does not care where it came from. Everything
that *produces* that graph lives here, behind one small interface, so that
NEXUS can latch onto any pipeline:

    RegistryTopology   the service registry (the default; ADR 0001)
    StaticTopology     a dict supplied by a caller (tests, benchmarks)
    OTelTopology       inferred from spans (Phase 1)
    K8sTopology        inferred from service discovery (later)

Adding a provider is the *only* work required to onboard a new pipeline's
shape. The reasoning layer never changes.
"""

from __future__ import annotations

from .config_loader import (
    config_to_topology,
    load_config,
    topology_from_config,
)
from .provider import (
    OTelTopology,
    RegistryTopology,
    ServiceMeta,
    StaticTopology,
    TopologyProvider,
    YAMLTopology,
    get_default_topology_provider,
)

__all__ = [
    "TopologyProvider",
    "ServiceMeta",
    "StaticTopology",
    "RegistryTopology",
    "OTelTopology",
    "YAMLTopology",
    "get_default_topology_provider",
    "load_config",
    "config_to_topology",
    "topology_from_config",
]
