import numpy as np
from typing import List, Dict, Tuple, Any, Optional

def calculate_zscore(history: List[float], current: float, floor_ratio: float = 0.05) -> Tuple[float, float, float, bool]:
    if not history or len(history) < 3:
        variance_floor = max(abs(current) * floor_ratio, 0.5)
        return 0.0, current, variance_floor, False

    mean_val = float(np.mean(history))
    std_val = float(np.std(history))
    variance_floor = max(std_val, floor_ratio * abs(mean_val))
    std_effective = max(variance_floor, 0.001)

    z = (current - mean_val) / std_effective
    is_anomaly = abs(z) > 3.0
    return float(z), mean_val, std_effective, is_anomaly

def calculate_ewma(series: List[float], alpha: float = 0.3) -> float:
    if not series:
        return 0.0
    s = series[0]
    for x in series[1:]:
        s = alpha * x + (1.0 - alpha) * s
    return float(s)

def classify_metric_primitive(metric_name: str) -> str:
    m = metric_name.lower()
    if any(k in m for k in ["latency", "duration", "delay", "rtt", "response_time", "ping"]):
        return "LATENCY"
    if any(k in m for k in ["rate", "rps", "qps", "requests", "throughput", "count"]):
        return "TRAFFIC"
    if any(k in m for k in ["error", "fail", "refuse", "timeout", "5xx", "drop", "abort"]):
        return "ERRORS"
    if any(k in m for k in ["cpu", "memory", "heap", "pool", "queue", "thread", "utilization", "in_flight", "conn", "saturation", "bytes"]):
        return "SATURATION"
    return "UNKNOWN"

def get_downstream_descendants(node: str, topology: Dict[str, List[str]]) -> List[str]:
    visited = []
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
    nodes: Optional[List[str]] = None
) -> Tuple[str, float, Dict[str, float]]:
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
        has_physical_drop = "refuse" in raw_val or "exit" in raw_val or "pause" in raw_val or "refuse" in err_msg or "timeout" in err_msg

        weight = max(log_z, 4.0 if has_physical_drop else 1.0)

        if primitive in ["ERRORS", "SATURATION"] or has_physical_drop:
            scores[target] += weight * 3.5
        elif primitive == "LATENCY":
            scores[target] += weight * 0.8
            descendants = get_downstream_descendants(target, active_topology)
            for d in descendants:
                if d in scores:
                    scores[d] += weight * 2.8
            if descendants:
                scores[target] *= 0.35
        elif primitive == "TRAFFIC":
            scores[target] += weight * 2.5
        else:
            scores[target] += weight * 1.5

    for log_entry in logs:
        l = str(log_entry).lower()
        for c in candidates:
            if c.lower() in l:
                scores[c] += 2.5
        if any(k in l for k in ["sigsegv", "fatal", "panic", "kill", "500", "oom", "exhaust"]):
            for c in candidates:
                if c.lower() in l:
                    scores[c] += 3.0

    for h in historical_matches:
        cause = str(h.get("rootCause") or "")
        sim = float(h.get("similarity", 0.0))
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

def evaluate_decision_policy(
    root_cause: str,
    confidence: float,
    node_metadata: Optional[Dict[str, Any]] = None
) -> Tuple[str, str]:
    meta = node_metadata or {}
    container_name = meta.get("container") or meta.get("container_name")
    node_type = meta.get("type", "service").lower()

    if container_name:
        action = f"docker restart {container_name}"
    elif node_type in ["database", "cache", "queue"]:
        action = f"restart {root_cause} (verify persistent storage and network socket)"
    elif node_type == "service":
        action = f"scale_replicas {root_cause} or restart process"
    else:
        action = f"restart {root_cause}"

    approval_mode = "AUTOMATIC" if confidence >= 0.80 else "MANUAL APPROVAL REQUIRED"
    return action, approval_mode
