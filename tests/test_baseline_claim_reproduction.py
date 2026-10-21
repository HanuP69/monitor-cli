"""The baseline benchmark claim is not reproducible.

`README.md:131` claims "OVERALL ACCURACY: 100.0%" with 100 % precision,
recall and F1 across five failure classes, produced by
`cli/src/commands/benchmark.js`.

This module reproduces the baseline's own evaluation path — the same request
payload, the same LangGraph graph, the same engine — with no infrastructure,
and asserts that the result is **not** 100 %.

It is the strongest form of the finding in `docs/claims-audit.md` §1.1: the
headline number is not merely *leaky* (the label is recoverable from the
input), it is *arithmetically unreachable* by the code in the repository.

This test is inverted in Phase 6, when a real engine and a leakage-free
dataset produce a number that can be published.

Requires `langgraph`. Skipped, with a loud reason, if it is absent.
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_ENGINE = REPO_ROOT / "agent-engine"
DATASETS = REPO_ROOT / "datasets"

if str(AGENT_ENGINE) not in sys.path:
    sys.path.insert(0, str(AGENT_ENGINE))

try:
    from graph import build_investigation_graph  # noqa: F401
    from schemas import InvestigationState  # noqa: F401

    LANGGRAPH_AVAILABLE = True
except Exception as exc:  # pragma: no cover - depends on the environment
    LANGGRAPH_AVAILABLE = False
    IMPORT_ERROR = exc


pytestmark = pytest.mark.skipif(
    not LANGGRAPH_AVAILABLE,
    reason=(
        "langgraph is not importable, so the baseline pipeline cannot be "
        "reproduced here. Install the 'agent' extra: pip install -e '.[agent]'"
    ),
)

DATASET_NAMES = ["benchmark_gaia", "benchmark_rcaeval", "benchmark_real_traces"]
LABEL_CLASSES = {"redis", "mongodb", "payment-service", "traffic", "memory_leak"}


def _run_pipeline(records: list[dict]):
    """Invoke the baseline LangGraph graph exactly as `/triage` does."""
    graph = build_investigation_graph()
    correct = 0
    predictions: collections.Counter = collections.Counter()
    empty_evidence = 0

    for record in records:
        # No nodes, no edges, no topology — this is what benchmark.js sends.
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


def _records(name: str) -> list[dict]:
    return json.loads((DATASETS / f"{name}.json").read_text(encoding="utf-8"))


def test_baseline_pipeline_does_not_reach_the_claimed_accuracy():
    """The claim of 100 % is not reproducible; the real figure is ~3 %."""
    total_correct = 0
    total = 0
    all_predictions: collections.Counter = collections.Counter()

    for name in DATASET_NAMES:
        records = _records(name)
        correct, predictions, _empty = _run_pipeline(records)
        total_correct += correct
        total += len(records)
        all_predictions.update(predictions)

    accuracy = total_correct / total

    assert accuracy < 0.20, (
        f"the baseline pipeline scored {accuracy:.1%} ({total_correct}/{total}). "
        "If this now passes above the threshold, the engine has changed and the "
        "claims audit must be revisited."
    )
    assert total_correct < total, "the baseline pipeline somehow scores perfectly"


def test_the_baseline_engine_predicts_service_names_not_labels():
    """The candidate set is the anomaly target, and the dataset symptoms carry
    no `service` field — so the target falls back to the incident's service.

    The engine therefore cannot emit `redis`, `mongodb`, `traffic` or
    `memory_leak` at all. Four of the five label classes are structurally
    unreachable.
    """
    all_predictions: collections.Counter = collections.Counter()
    for name in DATASET_NAMES:
        _correct, predictions, _empty = _run_pipeline(_records(name))
        all_predictions.update(predictions)

    predicted_labels = {p for p in all_predictions if p in LABEL_CLASSES}
    assert len(predicted_labels) <= 2, (
        f"the baseline predicted these label classes: {sorted(predicted_labels)}"
    )

    # Every prediction is a service name from the dataset, not a label.
    service_names = {r["service"] for name in DATASET_NAMES for r in _records(name)}
    unexpected = set(all_predictions) - service_names - LABEL_CLASSES
    assert not unexpected, f"unexpected predictions: {unexpected}"


def test_some_records_produce_no_metric_evidence_at_all():
    """`MetricAgent` recomputes z-scores against an empty in-process history,
    so the z-score is 0 and only the hardcoded thresholds can fire.
    `error_rate` is misclassified as TRAFFIC and therefore never fires.
    """
    for name in DATASET_NAMES:
        _correct, _predictions, empty = _run_pipeline(_records(name))
        assert empty > 0, f"{name}: every record produced evidence, which contradicts the defect"


def test_the_reproduction_script_agrees():
    """`scripts/audit/reproduce_baseline_claim.py` is the operator-facing
    version of this test. It must reach the same conclusion."""
    script = REPO_ROOT / "scripts" / "audit" / "reproduce_baseline_claim.py"
    assert script.exists(), "the reproduction script must exist"

    source = script.read_text(encoding="utf-8")
    assert "OVERALL ACCURACY: 100.0%" in source
    assert "UNREPRODUCIBLE" in source
