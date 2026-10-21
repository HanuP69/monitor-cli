"""The diagnosis engine.

**This is the baseline, not the engine.** It is the topological inference
this project inherited, moved here from `agent-engine/math_engine.py` so
that it lives inside the pure package (ADR 0006) and the product image does
not have to ship the legacy `agent-engine` directory.

Phase 5 replaced the *engine* (`nexus_core/engine.py`) with a real
probabilistic model. This one was kept deliberately, as the **baseline the
new engine has to beat**, and it is still what the evaluation compares
against. It is not used to diagnose production incidents.

**The move was behaviour-preserving, and that is asserted.**
`tests/test_core_diagnosis.py` runs both implementations over the same
inputs and requires identical output.

## Inherited defects, documented rather than quietly fixed

Two properties of this algorithm are wrong, and they are wrong in ways
that matter. They are pinned by tests so that Phase 5's change is visible.

**1. `classify_metric_primitive` misfiles error metrics.** The TRAFFIC
keywords are tested before the ERROR keywords, so `error_rate` — the most
diagnostic signal in an SRE system — is classified as TRAFFIC. It gets a
lower weight and never receives the downstream-propagation treatment that
ERRORS and SATURATION get.

**2. The output is a normalised score, not a posterior.** The scores are
softmaxed with a hand-tuned temperature. There are no priors, no
likelihoods and no hypothesis space, so the result has no meaning as a
probability — yet it is called a confidence, and it is the number that
would gate automatic remediation.

Both are recorded in `docs/claims-audit.md` and fixed in Phase 5, where
this module becomes a genuine probabilistic model with explicit priors,
named likelihood functions, correlated-evidence handling and an abstention
option.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

__all__ = [
    "classify_metric_primitive",
    "get_downstream_descendants",
    "infer_root_cause_topological",
    "TOPOLOGY_DOWNSTREAM_WEIGHT",
]

# How much a downstream symptom contributes to its upstream cause.
TOPOLOGY_DOWNSTREAM_WEIGHT = 2.8

# How much a node is damped when its descendants are also anomalous — it is
# more likely a symptom than a cause.
SYMPTOM_DAMPING = 0.35


def classify_metric_primitive(metric_name: str) -> str:
    """Classify a metric into a primitive family.

    **Inherited defect:** the TRAFFIC keywords are tested before the ERROR
    keywords, so `error_rate` is classified as TRAFFIC. See the module
    docstring.
    """
    m = metric_name.lower()
    if any(k in m for k in ["latency", "duration", "delay", "rtt", "response_time", "ping"]):
        return "LATENCY"
    if any(k in m for k in ["rate", "rps", "qps", "requests", "throughput", "count"]):
        return "TRAFFIC"
    if any(k in m for k in ["error", "fail", "refuse", "timeout", "5xx", "drop", "abort"]):
        return "ERRORS"
    if any(k in m for k in ["cpu", "memory", "heap", "pool", "queue", "thread",
                            "utilization", "in_flight", "conn", "saturation", "bytes"]):
        return "SATURATION"
    return "UNKNOWN"


def get_downstream_descendants(node: str, topology: Dict[str, List[str]]) -> List[str]:
    """Every node reachable downstream of `node`, breadth first."""
    visited: List[str] = []
    queue = list(topology.get(node, []))
    while queue:
        curr = queue.pop(0)
        if curr not in visited:
            visited.append(curr)
            for neighbor in topology.get(curr, []):
                if neighbor not in visited:
                    queue.append(neighbor)
    return visited


def infer_root_cause_topological(
    service: str,
    anomalies: List[Dict[str, Any]],
    logs: List[str],
    historical_matches: List[Dict[str, Any]],
    topology: Optional[Dict[str, List[str]]] = None,
    nodes: Optional[List[str]] = None,
) -> Tuple[str, float, Dict[str, float]]:
    """Rank the candidate causes for an incident.

    Returns `(root_cause, confidence, candidates)`.

    **Inherited defect:** `confidence` is a softmax over hand-weighted
    scores, not a posterior probability. See the module docstring.
    """
    active_topology = topology or {}
    candidate_set = set(nodes or [])

    for k, neighbors in active_topology.items():
        candidate_set.add(k)
        for n in neighbors:
            candidate_set.add(n)

    for a in anomalies:
        target = a.get("service") or a.get("target") or a.get("node")
        if target:
            candidate_set.add(target)

    if service:
        candidate_set.add(service)

    if not candidate_set:
        candidate_set = {service or "unknown-node"}

    candidates = sorted(list(candidate_set))
    scores = {c: 0.0 for c in candidates}

    for a in anomalies:
        metric = str(a.get("metric", ""))
        primitive = classify_metric_primitive(metric)
        try:
            z = abs(float(a.get("zScore", 0.0)))
        except (ValueError, TypeError):
            z = 0.0
        log_z = float(np.log1p(z))

        target = a.get("service") or a.get("target") or a.get("node") or service
        if target not in scores:
            scores[target] = 0.0

        raw_val = str(a.get("value", "")).lower()
        err_msg = str(a.get("error", "")).lower()
        has_physical_drop = ("refuse" in raw_val or "exit" in raw_val or "pause" in raw_val
                             or "refuse" in err_msg or "timeout" in err_msg)

        # **Inherited defect:** the floor of 1.0 means a metric that is not
        # anomalous at all still contributes a full unit of weight.
        weight = max(log_z, 4.0 if has_physical_drop else 1.0)

        if primitive in ["ERRORS", "SATURATION"] or has_physical_drop:
            scores[target] += weight * 3.5
        elif primitive == "LATENCY":
            scores[target] += weight * 0.8
            descendants = get_downstream_descendants(target, active_topology)
            for d in descendants:
                if d in scores:
                    scores[d] += weight * TOPOLOGY_DOWNSTREAM_WEIGHT
            if descendants:
                scores[target] *= SYMPTOM_DAMPING
        elif primitive == "TRAFFIC":
            scores[target] += weight * 2.5
        else:
            scores[target] += weight * 1.5

    for log_entry in logs:
        entry = str(log_entry).lower()
        for c in candidates:
            if c.lower() in entry:
                scores[c] += 2.5
        if any(k in entry for k in ["sigsegv", "fatal", "panic", "kill", "500", "oom", "exhaust"]):
            for c in candidates:
                if c.lower() in entry:
                    scores[c] += 3.0

    for h in historical_matches:
        cause = str(h.get("rootCause") or "")
        try:
            sim = float(h.get("similarity", 0.0))
        except (TypeError, ValueError):
            sim = 0.0
        if cause in scores and sim > 0.60:
            scores[cause] += (sim - 0.5) * 3.0

    max_val = max(scores.values()) if scores else 0.0
    temperature = 1.2
    exp_scores = {c: float(np.exp((scores[c] - max_val) / temperature)) for c in candidates}
    total_exp = sum(exp_scores.values()) or 1.0

    posteriors = {}
    for c in candidates:
        posteriors[c] = round(float(exp_scores[c] / total_exp), 4)

    ranked = sorted(posteriors.items(), key=lambda x: x[1], reverse=True)
    top_cause, top_conf = ranked[0]

    return top_cause, float(top_conf), posteriors
