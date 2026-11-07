"""The evidence provider interface.

An `EvidenceProvider` answers one question: *given an incident and the
pipeline's topology, what did the system observe?* The fixture stack's
implementation reads PostgreSQL tables. A production deployment would read
Prometheus, Loki and Tempo. The diagnosis engine cannot tell the difference
— it receives `EvidenceItem` either way.

The protocol is intentionally narrow. A provider pulls the two signal
sources the engine actually reasons over:

* **metric series** — the durable values behind a symptom, so a rising
  series can be told from a spike (`collect_metrics`);
* **traces** — the requests running through the affected components, the
  candidate trigger requests (`collect_traces`).

Symptoms themselves (the values recorded when the incident was raised) are
read by the collector directly, because they are part of the incident, not
of the environment.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol, Sequence, runtime_checkable

from .models import EvidenceItem

__all__ = ["EvidenceProvider"]


@runtime_checkable
class EvidenceProvider(Protocol):
    """Anything that can describe what a pipeline observed."""

    provenance: str

    def collect_metrics(
        self,
        conn: Any,
        pairs: Sequence[tuple[str, str]],
        around: datetime,
        lookbehind: int,
    ) -> list[EvidenceItem]:
        """The durable metric series for `(service, metric)` pairs."""
        ...

    def collect_traces(
        self,
        conn: Any,
        services: Sequence[str],
        around: datetime,
        *,
        wide: bool = False,
    ) -> list[EvidenceItem]:
        """The candidate trigger requests through `services` around `around`."""
        ...

    def collect_logs(
        self,
        conn: Any,
        services: Sequence[str],
        around: datetime,
        *,
        wide: bool = False,
    ) -> list[EvidenceItem]:
        """Log lines emitted by `services` around `around`.

        Defaults to nothing: a provider that has no log source simply
        contributes no log evidence, and the engine degrades to metrics
        plus topology (which is the honest behaviour).
        """
        return []
