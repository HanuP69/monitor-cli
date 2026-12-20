"""An observation and a single round of incident evidence."""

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
    round: int = 1
