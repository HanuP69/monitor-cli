"""Check the historical claim using the same pipeline as the standalone audit."""

import collections

import pytest

from scripts.audit.reproduce_baseline_claim import CLAIMED_PER_CLASS, run_pipeline


@pytest.fixture(scope="module")
def replay(benchmark_datasets):
    pytest.importorskip("langgraph")
    return {name: run_pipeline(records) for name, records in benchmark_datasets.items()}


def test_baseline_pipeline_does_not_reach_the_claimed_accuracy(replay, benchmark_datasets):
    total = sum(map(len, benchmark_datasets.values()))
    hits = sum(correct for correct, _, _ in replay.values())
    assert (hits, total) == (8, 250)


def test_the_baseline_engine_predicts_service_names_not_labels(replay, benchmark_datasets):
    predictions = collections.Counter()
    for _, counts, _ in replay.values():
        predictions.update(counts)
    services = {r["service"] for records in benchmark_datasets.values() for r in records}
    assert set(predictions) <= services
    assert set(predictions) & CLAIMED_PER_CLASS == {"payment-service"}


def test_some_records_produce_no_metric_evidence_at_all(replay):
    for name, (_, _, empty) in replay.items():
        assert empty > 0, name


def test_the_reproduction_script_agrees(repo_root):
    import subprocess
    import sys

    script = repo_root / "scripts" / "audit" / "reproduce_baseline_claim.py"
    result = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    assert result.returncode == 1, result.stderr
    assert "8/250 = 3.2%" in result.stdout
    assert "UNREPRODUCIBLE" in result.stdout
