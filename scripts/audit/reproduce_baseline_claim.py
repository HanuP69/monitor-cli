#!/usr/bin/env python
"""Reproduce the baseline benchmark claim, exactly as the baseline ran it.

This script answers one question: **could `README.md`'s "OVERALL ACCURACY:
100.0%" have been produced by the code in this repository?**

It runs the baseline's own evaluation path:

1. `cli/src/commands/benchmark.js` POSTs to `/triage` with
   `{incident_id, service, symptoms, logs}` — and crucially **without**
   `nodes`, `edges` or `topology`.
2. `agent-engine/main.py` builds `active_topology = {}` and invokes the
   LangGraph graph.
3. `agent-engine/graph.py` runs the MetricAgent, LogAgent, DependencyAgent
   and SupervisorAgent, and the Supervisor calls
   `infer_root_cause_topological`.

The script reproduces that path with no infrastructure, and reports the
accuracy it actually produces.

Usage:
    python scripts/audit/reproduce_baseline_claim.py
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
AGENT_ENGINE = REPO_ROOT / "agent-engine"
DATASETS = REPO_ROOT / "datasets"

if str(AGENT_ENGINE) not in sys.path:
    sys.path.insert(0, str(AGENT_ENGINE))

CLAIMED_ACCURACY = 1.0
CLAIMED_PER_CLASS = {"redis", "mongodb", "payment-service", "traffic", "memory_leak"}


def run_pipeline(records: list[dict]) -> tuple[int, collections.Counter, int]:
    """Run the baseline LangGraph pipeline over the records.

    Returns (correct, prediction counts, records with no metric evidence).
    """
    from graph import build_investigation_graph
    from schemas import InvestigationState

    graph = build_investigation_graph()
    correct = 0
    predictions: collections.Counter = collections.Counter()
    empty_evidence = 0

    for record in records:
        # Exactly what main.py builds for a request carrying no topology.
        state = InvestigationState(
            incident_id=record["id"],
            service=record["service"],
            nodes=[],
            edges=[],
            topology={},
            symptoms=record["symptoms"],
            logs=record.get("logs", []),
            historical_evidence=[],
        )
        result = graph.invoke(state)
        diagnosis = result.get("diagnosis") or {}
        root_cause = diagnosis.get("rootCause")

        predictions[root_cause] += 1
        if not (result.get("metric_evidence") or []):
            empty_evidence += 1
        if root_cause == record["truth"]:
            correct += 1

    return correct, predictions, empty_evidence


def main() -> int:
    print("=" * 78)
    print("  NEXUS // REPRODUCING THE BASELINE BENCHMARK CLAIM")
    print("=" * 78)
    print("  Claim under test (README.md:131):")
    print('      "OVERALL ACCURACY: 100.0%" across 5 classes, all at 100% F1')
    print()
    print("  Harness: cli/src/commands/benchmark.js -> POST /triage")
    print("           payload carries NO topology, NO nodes, NO edges")
    print("  Engine:  agent-engine/graph.py (LangGraph) -> math_engine.py")
    print("=" * 78)
    print()

    total_correct = 0
    total = 0
    all_predictions: collections.Counter = collections.Counter()

    for name in ("benchmark_gaia", "benchmark_rcaeval", "benchmark_real_traces"):
        records = json.loads((DATASETS / f"{name}.json").read_text(encoding="utf-8"))
        correct, predictions, empty = run_pipeline(records)
        total_correct += correct
        total += len(records)
        all_predictions.update(predictions)

        print(f"  {name}")
        print(f"    top-1 accuracy: {correct}/{len(records)} = {correct / len(records):.1%}")
        print(f"    records producing ZERO metric evidence: {empty}/{len(records)}")
        print(f"    distinct predictions: {dict(predictions)}")
        print()

    print("=" * 78)
    print(f"  ACTUAL (baseline pipeline, this repository): {total_correct}/{total} = {total_correct / total:.1%}")
    print(f"  CLAIMED (README.md:131):                  {total}/{total} = 100.0%")
    print("=" * 78)
    print()

    label_like = {p for p in all_predictions if p in CLAIMED_PER_CLASS}
    print("  Why the claim cannot hold:")
    print()
    print("   1. The candidate set is derived from the *anomaly targets*. The")
    print("      dataset symptoms carry no `service` field, so every target falls")
    print("      back to the incident's service name. The engine therefore")
    print("      predicts service names, only some of which are labels:")
    print(f"        predicted: {sorted(all_predictions)}")
    print(f"        labels   : {sorted(CLAIMED_PER_CLASS)}")
    print(f"        predicted values that are also labels: {sorted(label_like) or 'none'}")
    print()
    print("   2. `benchmark.js` sends no topology, so `get_downstream_descendants`")
    print("      always returns [] and the topology reasoning never runs.")
    print()
    print("   3. `MetricAgent` recomputes z-scores against an in-process history")
    print("      that starts empty, so z is 0 for every metric on the first")
    print("      record. Only the hardcoded thresholds (LATENCY>500,")
    print("      SATURATION>85) can produce evidence — and `error_rate` is")
    print("      misclassified as TRAFFIC, so it produces none at all.")
    print()
    print("   4. `benchmark.js` hardcodes the confusion matrix to exactly the")
    print("      five label classes, so precision cannot fall below 100% by")
    print("      construction for any prediction that lands inside the set —")
    print("      and predictions outside it are silently ignored.")
    print()

    if total_correct / total < CLAIMED_ACCURACY:
        print(f"  VERDICT: the claim is UNREPRODUCIBLE. The baseline pipeline scores "
              f"{total_correct / total:.1%}, not 100%.")
        print("          The number was not produced by the code in this repository.")
        return 1

    print("  VERDICT: the claim reproduces. No further action.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
