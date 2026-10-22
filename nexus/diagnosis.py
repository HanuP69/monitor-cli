"""The diagnosis interface.

The engine itself lives in `nexus_core.diagnosis` (ADR 0006), so it is
evaluable without infrastructure and the product image does not have to
ship the legacy `agent-engine` directory.

This module is the thin adapter the rest of the system talks to. It
normalises the shape of the result so that the CLI, the worker and the
evaluation harness all see the same thing.

The engine itself is `nexus_core.engine` — a genuine probabilistic model
with explicit priors, a named magnitude model, correlation handling and an
abstention option (Phase 5). This adapter normalises its result for the
rest of the system.

The legacy `nexus_core.diagnosis` — the inherited softmax — is retained as
the **baseline** the new engine is measured against, and
`agent-engine/` is deleted.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from nexus_core.engine import Evidence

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
    signature_metrics: list[str] | None = None,
) -> dict[str, Any]:
    """Diagnose one incident.

    Returns a dict with `rootCause`, `confidence` and `candidates`.

    `topology` is the dependency graph the engine reasons over. When it is
    not supplied the graph is read from `nexus.config.json` — but the
    *caller* should pass it, because the service registry in PostgreSQL is
    the source of truth (ADR 0001) and a file would be a second, divergent
    copy of the same graph.

    `signature_metrics` are the metrics that characterise the failure
    pattern, as identified by retrieval from the knowledge base. They tell
    the engine which symptom is the diagnostic one, so it can tell a source
    from a victim that happens to show a similar metric.
    """
    from nexus_core.engine import diagnose as engine_diagnose

    if topology is None:
        topology, nodes = topology_from_config(config_path)
    else:
        nodes = sorted(topology.keys())
        for neighbours in topology.values():
            for neighbour in neighbours:
                if neighbour not in nodes:
                    nodes.append(neighbour)

    evidence = [
        Evidence(
            kind=symptom.get("kind", "metric"),
            component=symptom.get("service") or symptom.get("target") or service,
            source=symptom.get("service") or symptom.get("target") or service,
            observed_value=symptom.get("value"),
            baseline_value=symptom.get("baseline"),
            z=symptom.get("zScore"),
            payload=symptom,
        )
        for symptom in symptoms
    ]
    for log_line in logs:
        component = _component_from_log(log_line) or service
        evidence.append(Evidence(
            kind="log", component=component, source="log", detail=log_line,
            payload={"message": log_line},
        ))

    verdict = engine_diagnose(
        service=service,
        evidence=evidence,
        topology=topology,
        signature_metrics=signature_metrics,
    )

    return {
        "rootCause": verdict.root_cause,
        "confidence": verdict.confidence,
        "candidates": verdict.candidates,
        "hypothesisSpace": verdict.hypothesis_space,
        "priors": verdict.priors,
        "margin": verdict.margin,
        "abstained": verdict.abstained,
        "abstainReason": verdict.abstain_reason,
        "contributions": verdict.contributions,
        "method": "bayesian_topological",
        "engine": "nexus_core.engine",
    }


def _component_from_log(log_line: str) -> str | None:
    """The component a log line is about, if it names one.

    The format is `[LEVEL] component: message`, which is what the fixtures
    emit.
    """
    if not log_line or ":" not in log_line:
        return None
    head = log_line.split("]", 1)[-1].split(":", 1)[0]
    candidate = head.strip()
    return candidate or None
