"""Evidence providers and models.

`nexus_core.engine` consumes `Evidence` — an observation with a component,
a value, a baseline and a z-score. *Where* that observation came from is an
adapter concern, and this package is where the adapters live.

    models.py     EvidenceItem / Collected — the transport shape
    provider.py   the EvidenceProvider protocol

The fixture stack's collector (metrics from `metric_samples`, traces from
`spans`, symptoms from `evidence`) is the first implementation. Prometheus,
Loki and Tempo adapters are future implementations of the same protocol, so
the engine never learns where its evidence came from.
"""

from __future__ import annotations

from .models import Collected, EvidenceItem
from .provider import EvidenceProvider

__all__ = ["EvidenceItem", "Collected", "EvidenceProvider", "get_default_evidence_provider"]


def get_default_evidence_provider() -> EvidenceProvider:
    """The evidence provider for the fixture stack.

    Imported lazily so that this package does not depend on the database at
    import time — `nexus_core` purity is unaffected, and a future
    Prometheus/Loki provider can be selected here by configuration.
    """
    from ..investigation import FixtureEvidenceProvider

    return FixtureEvidenceProvider()
