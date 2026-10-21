"""The diagnosis interface.

The engine itself lives in `nexus_core.diagnosis` (ADR 0006), so it is
evaluable without infrastructure and the product image does not have to
ship the legacy `agent-engine` directory.

This module is the thin adapter the rest of the system talks to. It
normalises the shape of the result so that the CLI, the worker and the
evaluation harness all see the same thing.

**Removal condition:** when `nexus_core.diagnosis` becomes a genuine
probabilistic model with explicit priors and named likelihood functions
(Phase 5), this adapter becomes a one-line delegation and the legacy
`agent-engine` package is deleted.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
LEGACY_ENGINE_DIR = REPO_ROOT / "agent-engine"

_legacy: Any = None


def _load_legacy_engine():
    """Load `agent-engine/math_engine.py` by path.

    Only used to prove that the move into `nexus_core` was faithful; see
    `tests/test_core_diagnosis.py`. The product does not depend on it.
    """
    global _legacy
    if _legacy is not None:
        return _legacy

    path = LEGACY_ENGINE_DIR / "math_engine.py"
    if not path.exists():
        return None

    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("nexus_legacy_math_engine", path)
    if spec is None or spec.loader is None:
        return None

    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    _legacy = module
    return _legacy


def legacy_available() -> bool:
    return _load_legacy_engine() is not None


def topology_from_config(config_path: Path | None = None) -> tuple[dict[str, list[str]], list[str]]:
    """Build the adjacency map the engine expects from `nexus.config.json`."""
    path = config_path or (REPO_ROOT / "nexus.config.json")
    if not path.exists():
        return {}, []

    raw = json.loads(path.read_text(encoding="utf-8"))
    nodes = [n["id"] for n in raw.get("nodes", [])]
    adjacency: dict[str, list[str]] = {n: [] for n in nodes}
    for edge in raw.get("topology", []):
        adjacency.setdefault(edge["from"], []).append(edge["to"])
    return adjacency, nodes


def diagnose(
    service: str,
    symptoms: list[dict[str, Any]],
    logs: list[str],
    historical: list[dict[str, Any]] | None = None,
    config_path: Path | None = None,
    topology: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Diagnose one incident.

    Returns a dict with `rootCause`, `confidence` and `candidates`.

    `topology` is the dependency graph the engine reasons over. When it is
    not supplied the graph is read from `nexus.config.json` — but the
    *caller* should pass it, because the service registry in PostgreSQL is
    the source of truth (ADR 0001) and a file would be a second, divergent
    copy of the same graph.
    """
    from nexus_core.diagnosis import infer_root_cause_topological

    if topology is None:
        topology, nodes = topology_from_config(config_path)
    else:
        nodes = sorted(topology.keys())
        for neighbours in topology.values():
            for neighbour in neighbours:
                if neighbour not in nodes:
                    nodes.append(neighbour)

    root_cause, confidence, candidates = infer_root_cause_topological(
        service=service,
        anomalies=symptoms,
        logs=logs,
        historical_matches=historical or [],
        topology=topology,
        nodes=nodes,
    )
    return {
        "rootCause": root_cause,
        "confidence": confidence,
        "candidates": candidates,
        "method": "graph_bayesian_topological_inversion",
        "engine": "nexus_core.diagnosis",
    }
