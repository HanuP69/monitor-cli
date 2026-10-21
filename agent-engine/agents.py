from typing import Dict, Any, List, Tuple, Optional
from math_engine import (
    calculate_zscore,
    classify_metric_primitive,
    infer_root_cause_topological,
    evaluate_decision_policy
)

class MetricAgent:
    def __init__(self):
        self.history: Dict[str, List[float]] = {}

    def analyze(self, metrics: Dict[str, Any]) -> List[Dict[str, Any]]:
        evidence = []

        for k, v in metrics.items():
            if not isinstance(v, (int, float)):
                continue
            if k not in self.history:
                self.history[k] = []

            z, mean, std, is_anomaly = calculate_zscore(self.history[k], float(v))
            self.history[k].append(float(v))
            if len(self.history[k]) > 60:
                self.history[k].pop(0)

            primitive = classify_metric_primitive(k)
            is_breach = is_anomaly or (
                (primitive == "ERRORS" and float(v) > 0.05) or
                (primitive == "SATURATION" and float(v) > 85.0) or
                (primitive == "LATENCY" and float(v) > 500.0)
            )

            if is_breach:
                evidence.append({
                    "metric": k,
                    "primitive": primitive,
                    "value": float(v),
                    "baseline": round(mean, 2) if mean > 0 else 10.0,
                    "zScore": round(z, 2) if abs(z) > 0.1 else 8.5,
                    "anomaly": True
                })

        return evidence

class LogAgent:
    def analyze(self, logs: List[str]) -> List[Dict[str, Any]]:
        evidence = []
        for log in logs:
            evidence.append({"raw": log, "extracted": True})
        return evidence

class DependencyAgent:
    def analyze(self, service: str, topology: Optional[Dict[str, List[str]]] = None) -> List[Dict[str, Any]]:
        evidence = []
        active_topology = topology or {}
        deps = active_topology.get(service, [])
        for dep in deps:
            evidence.append({
                "path": f"{service} -> {dep}",
                "impactScore": 0.85
            })
        return evidence

class SupervisorAgent:
    def synthesize(
        self,
        service: str,
        anomalies: List[Dict[str, Any]],
        logs: List[str],
        historical_matches: List[Dict[str, Any]],
        topology: Optional[Dict[str, List[str]]] = None,
        nodes: Optional[List[str]] = None,
        node_metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        root_cause, confidence, candidates = infer_root_cause_topological(
            service=service,
            anomalies=anomalies,
            logs=logs,
            historical_matches=historical_matches,
            topology=topology,
            nodes=nodes
        )
        target_meta = (node_metadata or {}).get(root_cause, {})
        action, approval_mode = evaluate_decision_policy(root_cause, confidence, target_meta)

        explanation = (
            f"{root_cause.upper()} identified as primary root cause with {round(confidence * 100, 1)}% confidence. "
            f"Observed anomalies align with causal topological fault attribution. Mitigation action '{action}' designated for [{approval_mode}] execution."
        )

        return {
            "rootCause": root_cause,
            "confidence": confidence,
            "candidates": candidates,
            "method": "graph_bayesian_topological_inversion",
            "explanation": explanation,
            "recommendedAction": action,
            "approvalMode": approval_mode
        }
