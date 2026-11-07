"""The evidence transport shape.

`EvidenceItem` is one observation with enough provenance to be audited:
which component produced it, when, what it measured, and against what
baseline. `Collected` is everything one collection round produced.

These were defined inside `nexus/investigation.py`; they live here now so
that an evidence *provider* can return them without importing the
collector, and so that a future non-fixture provider can be typed against
the same shape.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class EvidenceItem:
    """One observation, with enough provenance to be audited."""

    kind: str
    source: str
    observed_at: datetime
    component: str = ""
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
class Collected:
    """Everything one collection round produced."""

    incident_id: str
    service: str
    detected_at: datetime
    symptoms: list[EvidenceItem] = field(default_factory=list)
    evidence: list[EvidenceItem] = field(default_factory=list)
    topology: dict[str, list[str]] = field(default_factory=dict)
    metric_pairs: list[tuple[str, str]] = field(default_factory=list)
    affected: list[str] = field(default_factory=list)
    round: int = 1

    @property
    def all_evidence(self) -> list[EvidenceItem]:
        return self.symptoms + self.evidence
