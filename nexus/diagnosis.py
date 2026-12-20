"""Translate incident symptoms and logs into inputs for the Bayesian engine."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nexus_core.engine import Evidence, diagnose as engine_diagnose

from .topology import config_to_topology, load_config

REPO_ROOT = Path(__file__).resolve().parent.parent


def diagnose(
    service: str,
    symptoms: list[dict[str, Any]],
    logs: list[str],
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
    if topology is None:
        path = config_path or (REPO_ROOT / "nexus.config.json")
        topology = config_to_topology(load_config(path)) if path.exists() else {}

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

    return {**verdict.as_dict(), "engine": "nexus_core.engine"}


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
