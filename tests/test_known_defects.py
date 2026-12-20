"""Known-defect characterisation.

Every test in this file asserts the *current, defective* behaviour of the
baseline. They exist so that:

  1. The defects are recorded in executable form, not just prose — see
     `docs/claims-audit.md` for the narrative.
  2. When a defect is fixed, the corresponding test is **inverted in the same
     commit**. The diff then shows the behaviour changing from wrong to right,
     which is exactly what an interviewer should be able to read.

Each test names the file and line of the defect and the ADR that supersedes
it. Do not delete these tests — invert them.

**Already inverted in Phase 1** (the defect is fixed, the test now guards the
fix): the Kafka dependency, the compose stack, the disconnected incident
ledger, and the dataset-name lie.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from agents import MetricAgent
from math_engine import calculate_zscore, classify_metric_primitive


# --------------------------------------------------------------------------
# Defect: fabricated evidence values
# --------------------------------------------------------------------------

def test_defect_metric_agent_fabricates_a_zscore_of_8_5():
    """agents.py:40 — a statistically unremarkable metric is reported as Z=8.5.

    `round(z, 2) if abs(z) > 0.1 else 8.5` means any z below 0.1 is reported
    to the operator as a z-score of 8.5. The evidence matrix shown to a human
    therefore contains observations that were never made.

    Here `latency_ms` breaches only because it exceeds the hardcoded
    500 ms threshold (agents.py:31). The z-score is genuinely 0.0 — there
    is no history yet — but the operator is shown Z=8.5.

    Fixed by: ADR 0006 (evidence provenance).
    """
    agent = MetricAgent()
    evidence = agent.analyze({"latency_ms": 600.0})

    assert len(evidence) == 1, "a latency above 500 ms must breach the hardcoded threshold"
    assert evidence[0]["zScore"] == 8.5
    assert evidence[0]["anomaly"] is True


def test_defect_cold_start_presents_the_current_value_as_the_baseline():
    """agents.py:39 — `"baseline": round(mean, 2) if mean > 0 else 10.0`.

    `calculate_zscore` returns `mean_val = current` when there is no
    history (math_engine.py:6-7), so on a cold start the *current value* is
    published to the operator as the historical baseline.

    Fixed by: ADR 0006 (evidence provenance).
    """
    agent = MetricAgent()
    evidence = agent.analyze({"latency_ms": 600.0})

    assert evidence[0]["baseline"] == 600.0
    assert evidence[0]["baseline"] == evidence[0]["value"]


# --------------------------------------------------------------------------
# Defect: metric primitive misclassification by keyword ordering
# --------------------------------------------------------------------------

def test_defect_error_rate_is_classified_as_traffic_not_errors():
    """math_engine.py:29-34 — the TRAFFIC keywords are tested before the ERROR
    keywords, so `error_rate` (an error metric) is classified as TRAFFIC.

    Consequence: error metrics get a lower weight (2.5 vs 3.5) and never
    receive the downstream-propagation treatment that ERRORS and SATURATION
    get. The single most diagnostic signal in an SRE system is misfiled.

    This is not cosmetic: it is why the baseline pipeline produces **zero**
    metric evidence for traffic-class incidents (see
    `tests/test_baseline_claim_reproduction.py`).

    Fixed by: ADR 0006 (named, tested likelihood models).
    """
    assert classify_metric_primitive("error_rate") == "TRAFFIC"


def test_defect_error_rate_is_classified_as_traffic_even_with_5xx():
    assert classify_metric_primitive("http_5xx_rate") == "TRAFFIC"


def test_defect_saturation_thresholds_are_unit_incoherent():
    """agents.py:29-31 — `memory_mb` is SATURATION, so it breaches at 85.0.

    85 *megabytes* of heap is normal. The threshold was written for a
    percentage and applied to a byte count.
    """
    agent = MetricAgent()
    evidence = agent.analyze({"memory_mb": 90.0})
    assert evidence and evidence[0]["primitive"] == "SATURATION"
    assert evidence[0]["anomaly"] is True


# --------------------------------------------------------------------------
# Defect: a softmax is presented as a probability
# --------------------------------------------------------------------------

def test_defect_softmax_output_is_reported_as_99_percent_confidence():
    """math_engine.py:130-137 — hand-weighted scores are softmaxed with a
    hardcoded temperature of 1.2 and the result is labelled a posterior.

    A genuine posterior over five hypotheses with two correlated symptoms
    should not be 99.8 % confident. The number is systematically
    overconfident, and it is the number that gates automatic remediation
    (math_engine.py:162).

    Fixed by: ADR 0006 (calibrated posterior) and ADR 0008 (authorisation
    gate must not read an uncalibrated statistic).
    """
    from math_engine import infer_root_cause_topological

    _rc, confidence, _c = infer_root_cause_topological(
        service="payment-service",
        anomalies=[
            {"service": "redis", "metric": "redis_latency_ms", "value": 1620, "zScore": 18.2},
            {"service": "payment-service", "metric": "payment_latency_ms", "value": 2850, "zScore": 12.4},
        ],
        logs=["[ERROR] Connection pool exhausted: 100/100 connections in use"],
        historical_matches=[],
        topology={
            "gateway": ["order-service"],
            "order-service": ["payment-service", "inventory-service"],
            "payment-service": ["redis"],
            "inventory-service": ["mongodb"],
            "redis": [],
            "mongodb": [],
        },
        nodes=["gateway", "order-service", "payment-service", "inventory-service", "redis", "mongodb"],
    )
    assert confidence > 0.99


# --------------------------------------------------------------------------
# Defect: the action policy emits an arbitrary command string
# --------------------------------------------------------------------------

def test_defect_policy_emits_a_shell_command_string():
    """math_engine.py:154 — `f"docker restart {container_name}"`.

    Nothing executes it today, which is the only reason this is not a
    remote-code-execution hole. The pattern must be replaced by a typed
    catalogue before any executor exists.

    Fixed by: ADR 0008.
    """
    from math_engine import evaluate_decision_policy

    action, mode = evaluate_decision_policy(
        "redis", 0.95, {"type": "cache", "container": "nexus-redis"}
    )
    assert action == "docker restart nexus-redis"
    assert mode == "AUTOMATIC"


def test_defect_action_is_auto_executed_on_an_uncalibrated_threshold():
    """math_engine.py:162 — the 0.80 gate is applied to a softmax output."""
    from math_engine import evaluate_decision_policy

    _action, mode = evaluate_decision_policy("svc", 0.80, {"type": "service"})
    assert mode == "AUTOMATIC"


# --------------------------------------------------------------------------
# A flat baseline must not invent a z-score in the current detector.
# --------------------------------------------------------------------------

def test_flat_history_no_longer_produces_an_extreme_zscore():
    from nexus_core.stats import zscore

    history = [10.0] * 4
    assert calculate_zscore(history, 13.0)[0] == pytest.approx(6.0)
    assert zscore(13.0, history).z == 0.0


# --------------------------------------------------------------------------
# Defect: baselines live in process memory
# --------------------------------------------------------------------------

def test_defect_metric_baseline_lives_in_process_memory():
    """agents.py:11 — `self.history` is a per-instance dict.

    Consequences: a restart loses every baseline, and two worker processes
    hold two different baselines for the same metric, so the same telemetry
    produces different diagnoses depending on which worker received it.

    Fixed by: ADR 0001 (metric history in PostgreSQL).
    """
    agent = MetricAgent()
    assert agent.history == {}
    agent.analyze({"latency_ms": 100.0})
    assert agent.history, "history is held on the agent instance, not persisted"


# --------------------------------------------------------------------------
# The old API and broken data loader have been retired.
# --------------------------------------------------------------------------

def test_the_api_imports_without_a_vector_database(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "qdrant_client", None)
    from nexus.api.app import app
    assert any(route.path == "/api/health" for route in app.routes)


def test_the_legacy_directory_only_contains_the_executable_audit(repo_root: Path):
    assert {p.name for p in (repo_root / "agent-engine").glob("*.py")} == {
        "agents.py", "graph.py", "math_engine.py", "schemas.py",
    }


def test_kafka_has_been_removed_entirely(repo_root: Path):
    """ADR 0002. The baseline declared `aiokafka` and used `kafkajs` to
    publish to a broker with no consumer. Both are gone."""
    for path in (repo_root / "agent-engine").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*import\s+aiokafka", text, re.M), path.name
        assert not re.search(r"^\s*from\s+aiokafka", text, re.M), path.name

    requirements = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    assert "aiokafka" not in requirements


def test_the_incident_ledger_is_now_written_by_the_engine(repo_root: Path):
    """The baseline's engine diagnosed and nothing persisted the result.

    The engine now commits the incident and its pending event in one
    transaction (ADR 0003), through `nexus/api/incidents.py`.
    """
    incidents = (repo_root / "nexus" / "api" / "incidents.py").read_text(encoding="utf-8")
    assert "INSERT INTO incidents" in incidents
    assert "INSERT INTO outbox" in incidents
    assert "db.transaction()" in incidents

    # The outbox write must be inside the same transaction as the incident.
    assert "INSERT INTO outbox" in incidents.split("db.transaction()", 1)[1]


def test_the_dataset_name_is_now_read_from_the_manifest(repo_root: Path):
    """The baseline printed "GAIA Benchmark Suite" based on the *flag*, not
    the file it loaded. The new harness reads the provenance from
    `datasets/MANIFEST.json`."""
    evaluate = (repo_root / "nexus" / "evaluate.py").read_text(encoding="utf-8")
    assert "MANIFEST.json" in evaluate
    assert "provenance" in evaluate
    assert "detect_label_leakage" in evaluate

    manifest = json.loads(
        (repo_root / "datasets" / "MANIFEST.json").read_text(encoding="utf-8")
    )
    assert manifest["benchmark_gaia.json"]["provenance"] == "SYNTHETIC"
    assert "NOT the GAIA benchmark" in manifest["benchmark_gaia.json"]["origin"]


def test_the_readme_no_longer_claims_perfect_accuracy(repo_root: Path):
    """The withdrawn numbers must not creep back in."""
    readme = (repo_root / "README.md").read_text(encoding="utf-8")
    assert "OVERALL ACCURACY:          100.0%" not in readme
    assert "This section has been withdrawn" in readme
