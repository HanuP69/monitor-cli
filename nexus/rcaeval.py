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


def parse_case(case_dir, topology):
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

    # RCAEval has no reporting service. Use an observed component as the
    # fallback for unattributed logs, never the ground-truth service.
    return {
        "service": symptoms[0]["service"] if symptoms else "unknown",
        "symptoms": symptoms,
        "logs": logs,
        "topology": topology,
    }


def download_suite(suite, system, cache_dir):
    from huggingface_hub import snapshot_download

    prefix = suite.lower() + system + "_"
    snapshot_download(
        repo_id="phamquiluan/RCAEval",
        repo_type="dataset",
        allow_patterns=["cases.parquet", prefix + "*/metrics.parquet", prefix + "*/inject_time.txt"],
        local_dir=str(cache_dir),
    )


def load_cases(suite, system, cache_dir):
    import pandas as pd

    idx_path = cache_dir / "cases.parquet"
    if not idx_path.exists():
        download_suite(suite, system, cache_dir)
    df = pd.read_parquet(idx_path)
    mask = (df["suite"] == suite) & (df["system"] == system)
    return df[mask].reset_index(drop=True)


def run_evaluation(suite="RE2", system="ob", limit=None, cache_dir=None):
    from nexus import diagnosis
    from nexus_core.baseline import rule_based_diagnose, rule_based_multi_hop_diagnose
    from nexus_core.diagnosis import infer_root_cause_topological
    from nexus_core.engine import Evidence
    from nexus_core.calibration import Prediction, brier_score, expected_calibration_error, wilson_interval

    if cache_dir is None:
        cache_dir = Path.home() / ".cache" / "nexus" / "rcaeval"
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    topology = TOPOLOGIES[system.lower()]
    cases_df = load_cases(suite, system, cache_dir)

    if limit is not None:
        cases_df = cases_df.head(limit)

    if any(
        not (cache_dir / case / filename).exists()
        for case in cases_df["case"]
        for filename in ("metrics.parquet", "inject_time.txt")
    ):
        download_suite(suite, system, cache_dir)

    results = []
    predictions = []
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

        parsed = parse_case(case_dir, topology)
        if parsed is None:
            continue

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

        verdict = diagnosis.diagnose(**parsed)
        service = parsed["service"]
        leg_cause, _, leg_cands = infer_root_cause_topological(
            service=service, anomalies=parsed["symptoms"], logs=[],
            historical_matches=[], topology=topology, nodes=list(topology),
        )
        answers = {
            "bayesian_topological": verdict,
            "legacy_softmax": {"rootCause": leg_cause, "candidates": leg_cands},
            "rule_based": rule_based_diagnose(service, evidence, topology),
            "rule_based_multi_hop": rule_based_multi_hop_diagnose(service, evidence, topology),
        }

        # Read the label only after every engine has returned.
        truth = row["root_cause_service"]
        for name, answer in answers.items():
            prediction = Prediction(answer["candidates"], truth, bool(answer.get("abstained")))
            ranked = prediction.ranked[:3]
            stats = engine_stats[name]
            stats["top1"] += int(answer["rootCause"] == truth)
            stats["top3"] += int(truth in ranked)
            stats["abstain"] += int(prediction.abstained)
            if name == "bayesian_topological":
                predictions.append(prediction)
                top3 = ranked

        bay_match = verdict["rootCause"] == truth
        bay_top3 = truth in top3
        fault = row["fault"]
        per_fault.setdefault(fault, {"n": 0, "top1": 0, "top3": 0})
        per_fault[fault]["n"] += 1
        if bay_match:
            per_fault[fault]["top1"] += 1
        if bay_top3:
            per_fault[fault]["top3"] += 1

        results.append({
            "case": case_name,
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
                "rule_based": answers["rule_based"]["rootCause"],
                "rule_based_multi_hop": answers["rule_based_multi_hop"]["rootCause"],
            },
            "n_symptoms": len(parsed["symptoms"]),
            "truth_fault": fault,
            "has_logs": bool(parsed["logs"]),
        })

    if not results:
        return {"error": "no cases could be parsed", "results": []}

    n = len(results)
    top1 = engine_stats["bayesian_topological"]["top1"] / n
    top3_acc = engine_stats["bayesian_topological"]["top3"] / n
    abstain = engine_stats["bayesian_topological"]["abstain"] / n
    avg_conf = sum(r["confidence"] for r in results) / n

    ece, _ = expected_calibration_error(predictions)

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
        "n_skipped": len(cases_df) - n,
        "brier_score": brier_score(predictions),
        "ece": ece,
        "top1_accuracy": top1,
        "top1_wilson_ci": [round(ci_low, 4), round(ci_high, 4)],
        "top3_accuracy": top3_acc,
        "abstention_rate": abstain,
        "avg_confidence": avg_conf,
        "per_engine": per_engine,
        "per_fault": per_fault_out,
        "results": results,
    }
