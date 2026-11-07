"""Per-tenant fitting of the magnitude distributions (M1).

The engine's `DISTRIBUTIONS` are stated assumptions. Once a tenant has
enough confirmed incidents, the means and standard deviations can be
estimated from the data instead of asserted. This module ships the
*mechanism*; the fitting activates only above a threshold so a tenant
with no history keeps the honest defaults.

The fit is a simple method-of-moments estimate over the magnitudes of
evidence groups whose relation (self / dependency / unrelated) is known
from the confirmed root cause and the topology. It returns overrides in
the same shape `diagnose(distribution_overrides=...)` expects.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Sequence

from .engine import _state_for, relation, transitive_dependencies

__all__ = ["fit_distributions", "MIN_INCIDENTS_FOR_FIT"]


MIN_INCIDENTS_FOR_FIT = 200


def fit_distributions(
    confirmed: Sequence[dict[str, Any]],
    *,
    topology: dict[str, list[str]] | None = None,
) -> dict[str, tuple[float, float]] | None:
    """Fit per-state (mean, sigma) from confirmed incidents.

    Each record in `confirmed` must contain:
      - `root_cause`: the confirmed root cause component
      - `evidence`: the engine `Evidence` items (or dicts with component/z)
      - `topology`: the graph (or pass `topology` once for all)

    Returns `None` when there are fewer than `MIN_INCIDENTS_FOR_FIT`
    records, so the caller keeps the defaults. Otherwise returns overrides
    in the shape `{state: (mean, sigma)}`.
    """
    if len(confirmed) < MIN_INCIDENTS_FOR_FIT:
        return None

    by_state: dict[str, list[float]] = defaultdict(list)

    for record in confirmed:
        topo = record.get("topology") or topology
        if not topo:
            continue
        root = record.get("root_cause")
        if not root:
            continue
        cache: dict[str, set[str]] = {}
        for item in record.get("evidence", []):
            comp = getattr(item, "component", None)
            if comp is None and isinstance(item, dict):
                comp = item.get("component")
            z = getattr(item, "z", None)
            if z is None and isinstance(item, dict):
                z = item.get("z")
            if comp is None or z is None:
                continue
            rel = relation(comp, root, topo, cache)
            state = _state_for(rel)
            by_state[state].append(abs(float(z)))

    overrides: dict[str, tuple[float, float]] = {}
    for state, magnitudes in by_state.items():
        if len(magnitudes) < 5:
            continue
        mean = sum(magnitudes) / len(magnitudes)
        variance = sum((m - mean) ** 2 for m in magnitudes) / len(magnitudes)
        sigma = math.sqrt(variance) or 1.0
        overrides[state] = (round(mean, 4), round(sigma, 4))

    return overrides or None