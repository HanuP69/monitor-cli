"""The diagnosis interface, and the transitional adapter to the legacy engine.

`nexus_core` (ADR 0006) is the real home of the diagnosis engine, and it
lands in Phase 5. Until then this module exposes the same interface the new
code will use, backed by the baseline engine so that the Phase 1 port is
behaviour-preserving.

The legacy engine lives in a hyphenated directory (`agent-engine`) and is
not a package, so it is loaded by path. That is ugly and temporary. It is
here so that `nexus evaluate` keeps working across the port, and so the
characterisation tests in `tests/test_math_engine_characterization.py` and
the new evaluation harness exercise the same code during the transition.

**Removal condition:** this module's legacy path is deleted in Phase 5, when
`nexus_core.diagnosis` implements the same interface with a calibrated
posterior, explicit priors and named likelihood models.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
LEGACY_ENGINE_DIR = REPO_ROOT / "agent-engine"

_legacy: Any = None


def _load_legacy_engine():
    """Load `agent-engine/math_engine.py` by path."""
    global _legacy
    if _legacy is not None:
        return _legacy

    path = LEGACY_ENGINE_DIR / "math_engine.py"
    if not path.exists():
        return None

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
    import json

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
) -> dict[str, Any]:
    """Diagnose one incident.

    Returns a dict with `rootCause`, `confidence` and `candidates`, matching
    the shape the baseline produced, so the evaluation harness and the CLI
    render identically across the port.
    """
    engine = _load_legacy_engine()
    if engine is None:
        raise RuntimeError(
            "no diagnosis engine available: the legacy engine is missing and "
            "nexus_core has not landed yet (Phase 5)"
        )

    adjacency, nodes = topology_from_config(config_path)
    root_cause, confidence, candidates = engine.infer_root_cause_topological(
        service=service,
        anomalies=symptoms,
        logs=logs,
        historical_matches=historical or [],
        topology=adjacency,
        nodes=nodes,
    )
    return {
        "rootCause": root_cause,
        "confidence": confidence,
        "candidates": candidates,
        "method": "graph_bayesian_topological_inversion",
        "engine": "legacy",
    }
