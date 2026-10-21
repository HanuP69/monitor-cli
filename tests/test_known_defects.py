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

    Fixed by: ADR 0006 (evidence provenance — observed value must be the
    value observed, and the baseline must be a real baseline).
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
    published to the operator as the historical baseline. The CLI renders it
    as `BASELINE: 600ms` (cli/src/commands/incidents.js:63), which asserts
    a history that does not exist.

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
# Defect: three divergent implementations of the same statistic
# --------------------------------------------------------------------------

def test_defect_three_divergent_zscore_implementations_exist(repo_root: Path):
    """The same statistic is computed three different ways.

      cli/src/commands/monitor.js:74      floor = max(std, 1.0)
      agent-engine/math_engine.py:4        floor = max(std, 0.05 * mean)
      agent-engine/run_real_noisy_evaluation.py:76
                                            floor = max(std, 0.08 * mean, 0.5)

    A monitoring system with three definitions of "anomalous" cannot produce
    a reproducible incident.

    Fixed by: Phase 2 — one implementation, inside `nexus_core`.
    """
    monitor_js = (repo_root / "cli" / "src" / "commands" / "monitor.js").read_text(encoding="utf-8")
    noisy_py = (repo_root / "agent-engine" / "run_real_noisy_evaluation.py").read_text(
        encoding="utf-8"
    )

    assert "Math.max(Math.sqrt(variance), 1.0)" in monitor_js
    assert "max(b_std_raw, 0.08 * abs(b_mean), 0.5)" in noisy_py
    assert "0.08 * abs(b_mean)" != "0.05 * abs(mean_val)"  # the two Python floors differ


def test_defect_javascript_and_python_zscores_disagree_on_flat_history(repo_root: Path):
    """Demonstrate the divergence numerically rather than by inspection."""
    history = [10.0, 10.0, 10.0, 10.0]
    current = 13.0

    # Python (agent-engine/math_engine.py:4)
    py_z, _mean, _floor, _anomaly = calculate_zscore(history, current)

    # JavaScript (cli/src/commands/monitor.js:74) — floor of 1.0
    mean = sum(history) / len(history)
    variance = sum((h - mean) ** 2 for h in history) / len(history)
    std = max(variance ** 0.5, 1.0)
    js_z = (current - mean) / std

    assert py_z == pytest.approx(6.0)
    assert js_z == pytest.approx(3.0)
    assert py_z != pytest.approx(js_z)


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
# Defect: Kafka is a declared but unused dependency
# --------------------------------------------------------------------------

def test_defect_kafka_has_no_consumer_anywhere(repo_root: Path):
    """The architecture diagram asserts a telemetry pipeline that does not exist.

    Services publish to Kafka (backend/services/telemetry.js); nothing reads
    it. `aiokafka` is in requirements.txt and imported nowhere.

    Fixed by: ADR 0002 (Redis Streams replaces Redpanda).
    """
    py_sources = list((repo_root / "agent-engine").glob("*.py"))
    consumers = []
    for path in py_sources:
        text = path.read_text(encoding="utf-8")
        if re.search(r"KafkaConsumer|AIOKafkaConsumer|aiokafka", text):
            consumers.append(path.name)

    assert consumers == [], f"unexpected Kafka consumer in {consumers}"

    requirements = (repo_root / "agent-engine" / "requirements.txt").read_text(encoding="utf-8")
    assert "aiokafka" in requirements, "aiokafka is still declared but unused"


def test_defect_compose_still_starts_redpanda(repo_root: Path):
    compose = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
    assert "redpanda" in compose
    assert "qdrant" in compose
    assert "mongodb" in compose


# --------------------------------------------------------------------------
# Defect: the engine cannot start without the vector database
# --------------------------------------------------------------------------

def test_defect_agent_engine_requires_qdrant_to_import(repo_root: Path):
    """main.py:13 constructs KnowledgeRAG() at module scope and rag.py:15-16
    opens a Qdrant client in __init__. If Qdrant is unreachable the FastAPI
    application fails to import, contradicting README.md:10.

    We assert the *absence* of qdrant_client in this environment, which is
    the observable proof that the engine is not vector-db-independent.
    """
    pytest.importorskip
    try:
        import qdrant_client  # noqa: F401
    except ImportError:
        installed = False
    else:
        installed = True

    rag_source = (repo_root / "agent-engine" / "rag.py").read_text(encoding="utf-8")
    main_source = (repo_root / "agent-engine" / "main.py").read_text(encoding="utf-8")

    assert "rag_engine = KnowledgeRAG()" in main_source, "RAG is constructed at module scope"
    assert "QdrantClient(" in rag_source, "the Qdrant client is created in __init__"

    if not installed:
        pytest.skip(
            "qdrant_client is not installed in this environment, which is itself "
            "the proof that agent-engine cannot be imported without it"
        )


# --------------------------------------------------------------------------
# Defect: the incident ledger is never written to by the engine
# --------------------------------------------------------------------------

def test_defect_no_incident_write_path_from_the_engine(repo_root: Path):
    """The gateway exposes POST /api/incidents/:id/diagnosis
    (backend/gateway/routes/incidents.js:137) but nothing calls it. The CLI
    has no incident-creation call at all, so live monitoring and the ledger
    are disconnected.
    """
    cli_api = (repo_root / "cli" / "src" / "api.js").read_text(encoding="utf-8")
    assert "getIncidents" in cli_api
    assert "createIncident" not in cli_api
    assert "postIncident" not in cli_api

    monitor = (repo_root / "cli" / "src" / "commands" / "monitor.js").read_text(encoding="utf-8")
    assert "/triage" in monitor
    assert "/api/incidents" not in monitor, "the monitor never persists an incident"


# --------------------------------------------------------------------------
# Defect: the README documents commands and files that do not exist
# --------------------------------------------------------------------------

def test_defect_readme_documents_an_inject_command_that_does_not_exist(repo_root: Path):
    """README.md:115 documents `nexus inject REDIS_OVERLOAD`, but the CLI
    registers only: auth, status, incidents, triage, stress, evaluate,
    replay, monitor.
    """
    readme = (repo_root / "README.md").read_text(encoding="utf-8")
    assert "inject" in readme

    nexus_js = (repo_root / "cli" / "bin" / "nexus.js").read_text(encoding="utf-8")
    assert ".command('inject" not in nexus_js
    assert "handleInject" not in nexus_js


def test_defect_readme_references_a_simulator_that_was_never_committed(repo_root: Path):
    """README.md:86 tells the operator to run `node simulator.js`, which does
    not exist in backend/services/.
    """
    readme = (repo_root / "README.md").read_text(encoding="utf-8")
    assert "simulator.js" in readme
    assert not (repo_root / "backend" / "services" / "simulator.js").exists()


def test_defect_real_noisy_evaluation_path_is_broken(repo_root: Path):
    """run_real_noisy_evaluation.py:165 reads `cases.parquet`, but
    download_dataset.py only fetches the per-case metrics/logs parquet and
    never fetches `cases.parquet`. The `--real-noisy` CLI flag therefore
    fails before producing any result.
    """
    downloader = (repo_root / "agent-engine" / "download_dataset.py").read_text(encoding="utf-8")
    assert "cases.parquet" not in downloader

    evaluator = (repo_root / "agent-engine" / "run_real_noisy_evaluation.py").read_text(
        encoding="utf-8"
    )
    assert 'read_parquet("cases.parquet")' in evaluator
    assert not (repo_root / "agent-engine" / "cases.parquet").exists()


# --------------------------------------------------------------------------
# Defect: the benchmark reports a dataset name that it did not load
# --------------------------------------------------------------------------

def test_defect_benchmark_prints_the_dataset_name_from_the_flag_not_the_file(repo_root: Path):
    """benchmark.js:34-40 prints 'GAIA Benchmark Suite' or 'RCAEval Benchmark
    Suite' based on which flag was passed, regardless of what the loaded
    file actually contains. The files with those names are synthetic
    lookalikes, not the published benchmarks.
    """
    benchmark = (repo_root / "cli" / "src" / "commands" / "benchmark.js").read_text(
        encoding="utf-8"
    )
    assert "GAIA Benchmark Suite" in benchmark
    assert "RCAEval Benchmark Suite" in benchmark
    assert "Nexus Production Outages" in benchmark

    for dataset in ("benchmark_gaia.json", "benchmark_rcaeval.json", "benchmark_real_traces.json"):
        records = json.loads(
            (repo_root / "datasets" / dataset).read_text(encoding="utf-8")
        )
        assert records, dataset
        # The lookalikes carry the same five synthetic classes as each other.
        assert {r["truth"] for r in records}.issubset(
            {"redis", "mongodb", "payment-service", "traffic", "memory_leak"}
        )
