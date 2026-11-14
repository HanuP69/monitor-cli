"""Strategy pattern for incident diagnosis."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from nexus_core.engine import Evidence


class IDiagnosisStrategy(ABC):
    name: str = "base"

    @abstractmethod
    def diagnose(self, service: str, symptoms=None, logs=None, topology=None,
                 signature_metrics=None, config_path=None, **kwargs) -> dict[str, Any]:
        raise NotImplementedError

    def execute(self, *args, **kwargs) -> dict[str, Any]:
        return self.diagnose(*args, **kwargs)


def _build_evidence(service, symptoms, logs):
    evidence = []
    for symptom in symptoms or []:
        evidence.append(Evidence(
            kind=symptom.get("kind", "metric"),
            component=symptom.get("service") or symptom.get("target") or service,
            source=symptom.get("service") or symptom.get("target") or service,
            observed_value=symptom.get("value"),
            baseline_value=symptom.get("baseline"),
            z=symptom.get("zScore"),
            payload=symptom,
        ))
    for log_line in logs or []:
        component = None
        if log_line and ":" in log_line:
            head = log_line.split("]", 1)[-1].split(":", 1)[0]
            component = head.strip() or None
        evidence.append(Evidence(
            kind="log", component=component or service, source="log", detail=log_line,
            payload={"message": log_line},
        ))
    return evidence


def _topology(topology, config_path):
    if topology is not None:
        nodes = sorted(topology.keys())
        for neighbours in topology.values():
            for neighbour in neighbours:
                if neighbour not in nodes:
                    nodes.append(neighbour)
        return topology, nodes
    from nexus.diagnosis import topology_from_config
    return topology_from_config(config_path)


class BayesianDiagnosisStrategy(IDiagnosisStrategy):
    name = "bayesian"

    def diagnose(self, service, symptoms=None, logs=None, topology=None,
                 signature_metrics=None, config_path=None, **kwargs):
        from nexus.diagnosis import diagnose as run
        return run(
            service=service,
            symptoms=symptoms or [],
            logs=logs or [],
            topology=topology,
            signature_metrics=signature_metrics,
            config_path=config_path,
        )


class RuleBasedDiagnosisStrategy(IDiagnosisStrategy):
    name = "rule_based"

    def __init__(self, multi_hop: bool = True):
        self.multi_hop = multi_hop

    def diagnose(self, service, symptoms=None, logs=None, topology=None,
                 signature_metrics=None, config_path=None, **kwargs):
        from nexus_core import baseline
        from nexus_core.engine import transitive_dependencies
        topo, _ = _topology(topology, config_path)
        evidence = _build_evidence(service, symptoms, logs)
        if self.multi_hop:
            return baseline.rule_based_multi_hop_diagnose(service, evidence, topo)
        return baseline.rule_based_diagnose(service, evidence, topo)


class AgenticDiagnosisStrategy(IDiagnosisStrategy):
    name = "agentic"

    def diagnose(self, service, symptoms=None, logs=None, topology=None,
                 signature_metrics=None, config_path=None, **kwargs):
        # Best-effort: use agent-engine if available, otherwise Bayesian.
        try:
            from agent_engine.graph import run as agent_run  # type: ignore
            return agent_run(service=service, symptoms=symptoms, logs=logs, topology=topology)
        except Exception:
            return BayesianDiagnosisStrategy().diagnose(
                service=service, symptoms=symptoms, logs=logs, topology=topology,
                signature_metrics=signature_metrics, config_path=config_path,
            )


class DiagnosisContext:
    def __init__(self, strategy: IDiagnosisStrategy | None = None):
        self.strategy = strategy or BayesianDiagnosisStrategy()

    def set_strategy(self, strategy: IDiagnosisStrategy) -> None:
        self.strategy = strategy

    def switch_strategy(self, strategy: IDiagnosisStrategy) -> None:
        self.set_strategy(strategy)

    def diagnose(self, *args, **kwargs) -> dict[str, Any]:
        return self.strategy.diagnose(*args, **kwargs)

    def execute(self, *args, **kwargs) -> dict[str, Any]:
        return self.diagnose(*args, **kwargs)

    def run(self, *args, **kwargs) -> dict[str, Any]:
        return self.diagnose(*args, **kwargs)


# Aliases.
DiagnosisStrategy = IDiagnosisStrategy
StrategyContext = DiagnosisContext


__all__ = [
    "IDiagnosisStrategy",
    "DiagnosisStrategy",
    "BayesianDiagnosisStrategy",
    "RuleBasedDiagnosisStrategy",
    "AgenticDiagnosisStrategy",
    "DiagnosisContext",
    "StrategyContext",
]
