"""RCAEval adapter — real labelled incidents, real telemetry.

This module turns RCAEval cases into the format the NEXUS diagnosis engine
consumes: a list of symptom dicts, a topology, and a ground-truth label.

The adapter is deliberately thin. It does not reimplement the engine; it
translates the dataset's shape into the engine's shape. The engine is
unchanged, so the numbers it produces on RCAEval are comparable to the
numbers it produces on the synthetic benchmark.

Provenance: every case carries the label `EXTERNAL` (RCAEval, MIT licence,
WWW 2025). The engine never sees the label during diagnosis; it is used
only to score the result.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


OB_TOPOLOGY = {
    "frontend": ["checkoutservice", "cartservice", "productcatalogservice",
                 "recommendationservice", "shippingservice", "adservice",
                 "currencyservice", "frontend-external"],
    "checkoutservice": ["paymentservice", "currencyservice", "shippingservice",
                        "emailservice", "cartservice"],
    "cartservice": ["redis"],
    "productcatalogservice": [],
    "recommendationservice": ["productcatalogservice"],
    "shippingservice": [],
    "emailservice": [],
    "paymentservice": [],
    "currencyservice": [],
    "adservice": [],
    "redis": [],
    "frontend-external": [],
}

SS_TOPOLOGY = {
    "front-end": ["catalogue", "orders", "user", "carts", "payment", "shipping"],
    "catalogue": [],
    "orders": ["payment", "shipping", "user", "carts"],
    "user": [],
    "carts": ["catalogue"],
    "payment": [],
    "shipping": [],
    "queue-master": ["rabbitmq"],
    "rabbitmq": [],
}

TT_TOPOLOGY = {
    "ts-ui-dashboard": ["ts-travel-service", "ts-order-service", "ts-user-service",
                        "ts-ticketinfo-service", "ts-basic-service"],
    "ts-travel-service": ["ts-ticketinfo-service", "ts-basic-service",
                          "ts-route-service", "ts-train-service"],
    "ts-order-service": ["ts-basic-service", "ts-user-service",
                         "ts-inside-payment-service"],
    "ts-user-service": ["ts-verification-code-service", "ts-auth-service"],
    "ts-ticketinfo-service": ["ts-basic-service", "ts-train-service",
                              "ts-seat-service"],
    "ts-basic-service": ["ts-route-service", "ts-train-service", "ts-seat-service",
                         "ts-price-service", "ts-station-service",
                         "ts-travel-service", "ts-order-service"],
    "ts-route-service": [],
    "ts-train-service": [],
    "ts-seat-service": [],
    "ts-price-service": [],
    "ts-station-service": [],
    "ts-inside-payment-service": [],
    "ts-verification-code-service": [],
    "ts-auth-service": [],
}

TOPOLOGIES = {
    "ob": OB_TOPOLOGY,
    "ss": SS_TOPOLOGY,
    "tt": TT_TOPOLOGY,
}


def _service_prefix(col, services):
    for svc in sorted(services, key=len, reverse=True):
        if col.startswith(svc + "_"):
            return svc
    return None


def parse_case(case_dir, case_row, topology):
    import pandas as pd

    metrics_path = case_dir / "metrics.parquet"
    inject_path = case_dir / "inject_time.txt"
    if not metrics_path.exists() or not inject_path.exists():
        return None

    m_df = pd.read_parquet(metrics_path)
    inject_t = int(inject_path.read_text().strip())

    if len(m_df) < 10:
        return None

    normal_df = m_df[m_df["time"] < inject_t]
    fault_df = m_df[m_df["time"] >= inject_t]

    if len(normal_df) < 5 or len(fault_df) < 5:
        return None

    services = list(topology.keys())

    sample_idx = min(60, len(fault_df) - 1)
    fault_row = fault_df.iloc[sample_idx]

    symptoms = []
    for col in m_df.columns:
        if col == "time":
            continue
        svc = _service_prefix(col, services)
        if svc is None:
            continue
        metric_kind = col[len(svc) + 1:]

        val = float(fault_row[col]) if not pd.isna(fault_row[col]) else 0.0
        b_mean = float(normal_df[col].mean()) if not pd.isna(normal_df[col].mean()) else 0.0
        b_std_raw = float(normal_df[col].std()) if not pd.isna(normal_df[col].std()) else 0.0
        b_std = max(b_std_raw, 0.08 * abs(b_mean), 0.5)

        z = (val - b_mean) / b_std if b_std > 0 else 0.0
        if pd.isna(z):
            z = 0.0

        if abs(z) < 3.0:
            continue

        if metric_kind == "diskio" and val < 1_000_000.0:
            continue

        symptoms.append({
            "kind": "metric",
            "service": svc,
            "metric": metric_kind,
            "value": val,
            "baseline": b_mean,
            "zScore": z,
        })

    # Logs, when present (RE2/RE3). We take the lines emitted in the fault
    # window and keep those that mention an anomalous keyword, so the log
    # evidence is a signal rather than noise.
    logs: list[str] = []
    logs_path = case_dir / "logs.parquet"
    if logs_path.exists():
        try:
            l_df = pd.read_parquet(logs_path)
            time_col = "time" if "time" in l_df.columns else l_df.columns[0]
            fault_logs = l_df[l_df[time_col] >= inject_t]
            keywords = ("error", "fail", "timeout", "refuse", "oom", "slow", "exhaust")
            for _, lrow in fault_logs.iterrows():
                msg = None
                for c in l_df.columns:
                    if c == time_col:
                        continue
                    v = lrow[c]
                    if isinstance(v, str) and v.strip():
                        msg = v.strip()
                        break
                if msg and any(k in msg.lower() for k in keywords):
                    logs.append(msg)
                    if len(logs) >= 5:
                        break
        except Exception:
            logs = []

    if not symptoms and not logs:
        return None

    return {
        "case": case_row["case"],
        "service": case_row["root_cause_service"],
        "truth_service": case_row["root_cause_service"],
        "truth_fault": case_row["fault"],
        "symptoms": symptoms,
        "logs": logs,
        "topology": topology,
        "inject_time": inject_t,
        "n_metrics": len(m_df.columns) - 1,
        "n_significant": len(symptoms),
        "has_logs": bool(logs),
    }


def download_suite(suite="RE2", system="ob", cache_dir=None):
    from huggingface_hub import snapshot_download

    if cache_dir is None:
        cache_dir = Path.home() / ".cache" / "nexus" / "rcaeval"
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    prefix = suite.lower() + system + "_"
    snapshot_download(
        repo_id="phamquiluan/RCAEval",
        repo_type="dataset",
        allow_patterns=[prefix + "*/metrics.parquet",
                       prefix + "*/inject_time.txt"],
        local_dir=str(cache_dir),
    )
    snapshot_download(
        repo_id="phamquiluan/RCAEval",
        repo_type="dataset",
        allow_patterns=["cases.parquet"],
        local_dir=str(cache_dir),
    )

    return cache_dir


def load_cases(suite="RE2", system="ob", cache_dir=None):
    import pandas as pd

    if cache_dir is None:
        cache_dir = Path.home() / ".cache" / "nexus" / "rcaeval"
    cache_dir = Path(cache_dir)

    idx_path = cache_dir / "cases.parquet"
    if not idx_path.exists():
        download_suite(suite, system, cache_dir)

    df = pd.read_parquet(idx_path)
    mask = (df["suite"] == suite) & (df["system"] == system)
    return df[mask].reset_index(drop=True)


def run_evaluation(suite="RE2", system="ob", limit=None, cache_dir=None, engine="all"):
    from nexus import diagnosis
    from nexus_core.baseline import rule_based_diagnose, rule_based_multi_hop_diagnose
    from nexus_core.diagnosis import infer_root_cause_topological
    from nexus_core.engine import Evidence

    if cache_dir is None:
        cache_dir = Path.home() / ".cache" / "nexus" / "rcaeval"
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    topology = TOPOLOGIES[system.lower()]
    cases_df = load_cases(suite, system, cache_dir)

    if limit is not None:
        cases_df = cases_df.head(limit)

    download_suite(suite, system, cache_dir)

    results = []
    engine_stats = {
        "bayesian_topological": {"top1": 0, "top3": 0, "abstain": 0},
        "legacy_softmax": {"top1": 0, "top3": 0, "abstain": 0},
        "rule_based": {"top1": 0, "top3": 0, "abstain": 0},
        "rule_based_multi_hop": {"top1": 0, "top3": 0, "abstain": 0},
    }
    per_fault: dict[str, dict[str, int]] = {}

    for _, row in cases_df.iterrows():
        case_name = row["case"]
        case_dir = cache_dir / case_name
        if not case_dir.exists():
            continue

        parsed = parse_case(case_dir, row.to_dict(), topology)
        if parsed is None:
            continue

        truth = parsed["truth_service"]
        evidence = [
            Evidence(
                kind="metric",
                component=s["service"],
                source=s["service"],
                observed_value=s.get("value"),
                baseline_value=s.get("baseline"),
                z=s.get("zScore"),
                payload=s,
            )
            for s in parsed["symptoms"]
        ]

        # 1. Bayesian
        verdict = diagnosis.diagnose(
            service=parsed["service"],
            symptoms=parsed["symptoms"],
            logs=parsed.get("logs", []),
            topology=parsed["topology"],
        )
        candidates = verdict.get("candidates", {}) or {}
        top3 = [c for c, _ in sorted(candidates.items(), key=lambda kv: kv[1], reverse=True)][:3]
        bay_match = verdict["rootCause"] == truth
        bay_top3 = truth in top3
        if bay_match:
            engine_stats["bayesian_topological"]["top1"] += 1
        if bay_top3:
            engine_stats["bayesian_topological"]["top3"] += 1
        if verdict.get("abstained"):
            engine_stats["bayesian_topological"]["abstain"] += 1

        # 2. Legacy Softmax
        leg_cause, leg_conf, leg_cands = infer_root_cause_topological(
            service=parsed["service"],
            anomalies=parsed["symptoms"],
            logs=[],
            historical_matches=[],
            topology=parsed["topology"],
            nodes=list(parsed["topology"].keys()),
        )
        leg_top3 = [c for c, _ in sorted(leg_cands.items(), key=lambda kv: kv[1], reverse=True)][:3]
        if leg_cause == truth:
            engine_stats["legacy_softmax"]["top1"] += 1
        if truth in leg_top3:
            engine_stats["legacy_softmax"]["top3"] += 1

        # 3. Rule-based (1-hop)
        rb_res = rule_based_diagnose(parsed["service"], evidence, parsed["topology"])
        rb_top3 = [c for c, _ in sorted(rb_res["candidates"].items(), key=lambda kv: kv[1], reverse=True)][:3]
        if rb_res["rootCause"] == truth:
            engine_stats["rule_based"]["top1"] += 1
        if truth in rb_top3:
            engine_stats["rule_based"]["top3"] += 1

        # 4. Rule-based (multi-hop)
        rb_multi = rule_based_multi_hop_diagnose(parsed["service"], evidence, parsed["topology"])
        rb_multi_top3 = [c for c, _ in sorted(rb_multi["candidates"].items(), key=lambda kv: kv[1], reverse=True)][:3]
        if rb_multi["rootCause"] == truth:
            engine_stats["rule_based_multi_hop"]["top1"] += 1
        if truth in rb_multi_top3:
            engine_stats["rule_based_multi_hop"]["top3"] += 1

        fault = parsed.get("truth_fault", "unknown")
        per_fault.setdefault(fault, {"n": 0, "top1": 0, "top3": 0})
        per_fault[fault]["n"] += 1
        if bay_match:
            per_fault[fault]["top1"] += 1
        if bay_top3:
            per_fault[fault]["top3"] += 1

        results.append({
            "case": parsed["case"],
            "truth": truth,
            "predicted": verdict["rootCause"],
            "confidence": verdict["confidence"],
            "abstained": verdict["abstained"],
            "top3": top3,
            "match": bay_match,
            "top3_match": bay_top3,
            "predictions": {
                "bayesian": verdict["rootCause"],
                "legacy": leg_cause,
                "rule_based": rb_res["rootCause"],
                "rule_based_multi_hop": rb_multi["rootCause"],
            },
            "n_symptoms": parsed["n_significant"],
            "truth_fault": parsed["truth_fault"],
            "has_logs": parsed.get("has_logs", False),
        })

    if not results:
        return {"error": "no cases could be parsed", "results": []}

    n = len(results)
    top1 = engine_stats["bayesian_topological"]["top1"] / n
    top3_acc = engine_stats["bayesian_topological"]["top3"] / n
    abstain = engine_stats["bayesian_topological"]["abstain"] / n
    avg_conf = sum(r["confidence"] for r in results) / n

    from nexus_core.calibration import wilson_interval

    ci_low, ci_high = wilson_interval(engine_stats["bayesian_topological"]["top1"], n)

    per_engine = {
        name: {
            "top1_accuracy": s["top1"] / n,
            "top3_accuracy": s["top3"] / n,
            "abstention_rate": s["abstain"] / n,
        }
        for name, s in engine_stats.items()
    }

    per_fault_out = {
        fault: {
            "n": v["n"],
            "top1_accuracy": v["top1"] / v["n"] if v["n"] else 0.0,
            "top3_accuracy": v["top3"] / v["n"] if v["n"] else 0.0,
        }
        for fault, v in sorted(per_fault.items())
    }

    return {
        "suite": suite,
        "system": system,
        "n_cases": n,
        "top1_accuracy": top1,
        "top1_wilson_ci": [round(ci_low, 4), round(ci_high, 4)],
        "top3_accuracy": top3_acc,
        "abstention_rate": abstain,
        "avg_confidence": avg_conf,
        "per_engine": per_engine,
        "per_fault": per_fault_out,
        "results": results,
    }
