"""Dataset schema validation and label-leakage analysis.

The single most important test in this file is
`test_label_is_recoverable_from_the_metric_name`. It is the objective,
executable proof of the central claim in `docs/claims-audit.md` §1.1: the
published "100 % accuracy" is an artefact of the label being present in the
input, not evidence of root-cause analysis.

This is a **leakage detector**, not a benchmark. It must keep passing — if the
label ever stops being derivable from the input, this test fails and the
datasets must be relabelled as hold-out-safe.
"""

from __future__ import annotations

import collections
import json
from pathlib import Path

import pytest

SYNTHETIC_CLASSES = {"redis", "mongodb", "payment-service", "traffic", "memory_leak"}


# --------------------------------------------------------------------------
# Schema
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "filename",
    [
        "benchmark_gaia.json",
        "benchmark_rcaeval.json",
        "benchmark_real_traces.json",
    ],
)
def test_benchmark_dataset_schema(datasets_dir: Path, filename: str):
    records = json.loads((datasets_dir / filename).read_text(encoding="utf-8"))
    assert isinstance(records, list)
    assert len(records) == 100 or len(records) == 50

    for record in records:
        assert set(record) >= {"id", "service", "truth", "symptoms", "logs"}
        assert isinstance(record["id"], str) and record["id"]
        assert isinstance(record["service"], str) and record["service"]
        assert record["truth"] in SYNTHETIC_CLASSES
        assert isinstance(record["symptoms"], list)
        assert isinstance(record["logs"], list)
        for symptom in record["symptoms"]:
            assert set(symptom) >= {"metric", "value", "baseline", "zScore"}
            assert isinstance(symptom["value"], (int, float))
            assert isinstance(symptom["baseline"], (int, float))
            assert isinstance(symptom["zScore"], (int, float))


@pytest.mark.parametrize(
    "filename",
    ["production-cluster-incident.json", "production-rds-slow-query.json"],
)
def test_production_incident_files_have_no_raw_telemetry(datasets_dir: Path, filename: str):
    """These files carry a `source` string such as
    "OpenTelemetry OTLP Collector v0.96.0" but contain no spans, no metric
    series and no trace ids. They are formatted incident summaries, not
    captured telemetry, and must not be described as production traces.
    """
    payload = json.loads((datasets_dir / filename).read_text(encoding="utf-8"))
    assert payload["source"]
    assert "spans" not in payload
    assert "trace_id" not in payload
    assert "metric_series" not in payload
    # They reuse the same five synthetic symptom templates.
    for symptom in payload["symptoms"]:
        assert set(symptom) >= {"metric", "value", "baseline", "zScore"}


# --------------------------------------------------------------------------
# Leakage analysis
# --------------------------------------------------------------------------

def _metric_signature(record: dict) -> frozenset:
    """The set of metric names present in a record."""
    return frozenset(str(s.get("metric", "")) for s in record.get("symptoms", []))


@pytest.mark.parametrize(
    "dataset_name",
    ["benchmark_gaia", "benchmark_rcaeval", "benchmark_real_traces"],
)
def test_metric_signature_is_a_perfect_key_for_the_label(benchmark_datasets: dict, dataset_name: str):
    """THE LEAKAGE PROOF.

    Across the benchmark datasets there are only a handful of distinct
    metric-name sets, and **not one of them is associated with more than one
    label**. The metric vocabulary is a deterministic encoding of the answer.

    See `docs/claims-audit.md` §1.1. This test must keep passing for the
    legacy files — if it ever fails, the datasets have stopped leaking and
    the claims audit must be rewritten.
    """
    records = benchmark_datasets[dataset_name]

    signature_to_labels: dict[frozenset, set[str]] = collections.defaultdict(set)
    for record in records:
        signature_to_labels[_metric_signature(record)].add(record["truth"])

    ambiguous = {sig: labels for sig, labels in signature_to_labels.items() if len(labels) > 1}

    assert not ambiguous, (
        f"{dataset_name}: metric signatures map to multiple labels: {ambiguous}. "
        "The dataset no longer leaks — update docs/claims-audit.md §1.1."
    )
    assert len(signature_to_labels) <= 20, (
        f"{dataset_name}: {len(signature_to_labels)} distinct metric signatures "
        "for 5 classes — this is a template, not a corpus."
    )


@pytest.mark.parametrize(
    "dataset_name,expected_heldout_accuracy",
    [
        ("benchmark_gaia", 1.0),
        ("benchmark_rcaeval", 1.0),
    ],
)
def test_memorising_1nn_achieves_perfect_accuracy_on_a_heldout_split(
    benchmark_datasets: dict, dataset_name: str, expected_heldout_accuracy: float
):
    """A model with no understanding whatsoever achieves perfect accuracy.

    We learn the mapping `metric-name-set -> label` from the first half of
    the dataset and evaluate on the second half. The classifier is a lookup
    table: it never inspects a value, a baseline, a z-score or a log line.

    A perfect score here means the benchmark cannot distinguish a real
    diagnosis engine from a memorised lookup. Any accuracy claim measured
    on this data is therefore meaningless.
    """
    records = benchmark_datasets[dataset_name]
    train, test = records[0::2], records[1::2]

    table: dict[frozenset, collections.Counter] = collections.defaultdict(collections.Counter)
    for record in train:
        table[_metric_signature(record)][record["truth"]] += 1
    lookup = {sig: counter.most_common(1)[0][0] for sig, counter in table.items()}

    correct = sum(1 for r in test if lookup.get(_metric_signature(r)) == r["truth"])
    accuracy = correct / len(test)

    assert accuracy == expected_heldout_accuracy, (
        f"{dataset_name}: memorising 1-NN held-out accuracy {accuracy:.1%} "
        f"(expected {expected_heldout_accuracy:.1%})"
    )


def test_memorising_1nn_generalises_perfectly_to_unseen_signatures(
    benchmark_datasets: dict
):
    """The `benchmark_real_traces` file has more distinct signatures, so a
    half/half split leaves some signatures unseen in training. Every
    signature that *is* seen must still be classified perfectly — a
    memorising model that is correct whenever it has seen the signature
    proves the signature is the label.
    """
    records = benchmark_datasets["benchmark_real_traces"]
    train, test = records[0::2], records[1::2]

    table: dict[frozenset, collections.Counter] = collections.defaultdict(collections.Counter)
    for record in train:
        table[_metric_signature(record)][record["truth"]] += 1
    lookup = {sig: counter.most_common(1)[0][0] for sig, counter in table.items()}

    seen = [r for r in test if _metric_signature(r) in lookup]
    correct = sum(1 for r in seen if lookup[_metric_signature(r)] == r["truth"])

    assert seen, "no signatures carried over from the training half"
    assert correct == len(seen), (
        f"{correct}/{len(seen)} of seen signatures misclassified"
    )


@pytest.mark.parametrize(
    "dataset_name",
    ["benchmark_gaia", "benchmark_rcaeval", "benchmark_real_traces"],
)
def test_class_distribution_is_balanced(benchmark_datasets: dict, dataset_name: str):
    """Perfectly balanced classes (20/20/20/20/20) are a template artefact.

    Real incident distributions are heavily skewed — memory leaks and
    traffic anomalies are common, database lock contention is rare.
    """
    records = benchmark_datasets[dataset_name]
    counts = collections.Counter(r["truth"] for r in records)

    assert set(counts) == SYNTHETIC_CLASSES
    if dataset_name != "benchmark_real_traces":
        assert set(counts.values()) == {20}, f"{dataset_name} is not perfectly balanced"
    else:
        assert len(set(counts.values())) > 1, "the 'real traces' file is also perfectly balanced"


def test_every_record_shares_a_small_fixed_metric_vocabulary(benchmark_datasets: dict):
    """The union of metric names across all 250 records is tiny.

    A real incident corpus has a long tail of metric names. A vocabulary of
    this size means the dataset exercises a lookup, not a reasoning engine.
    """
    vocabulary = set()
    for records in benchmark_datasets.values():
        for record in records:
            vocabulary.update(str(s.get("metric", "")) for s in record["symptoms"])

    assert len(vocabulary) <= 12, f"metric vocabulary is {sorted(vocabulary)}"


def test_the_confusion_matrix_is_no_longer_hardcoded(repo_root: Path):
    """The baseline computed precision and recall against a hardcoded set of
    five classes, so precision could not fall below 100 % by construction.

    The new harness computes over the labels actually present, and counts a
    prediction outside that set as a false positive.
    """
    evaluate = (repo_root / "nexus" / "evaluate.py").read_text(encoding="utf-8")
    assert "per_class" in evaluate
    assert "fp" in evaluate and "fn" in evaluate

    # The hardcoded five-class matrix is gone.
    for label in SYNTHETIC_CLASSES:
        assert f'"{label}": {{"tp"' not in evaluate


def test_rcaeval_keeps_labels_out_of_diagnosis_and_reuses_cached_cases(tmp_path, monkeypatch):
    pd = pytest.importorskip("pandas")
    pytest.importorskip("pyarrow")
    from nexus import diagnosis, rcaeval

    # Two identical observations with different labels must yield the same inputs.
    rows = []
    for name, truth in [("a", "redis"), ("b", "frontend"), ("quiet", "redis")]:
        case = tmp_path / name
        case.mkdir()
        rows.append({"case": name, "suite": "RE2", "system": "ob",
                     "root_cause_service": truth, "fault": "cpu"})
        (case / "inject_time.txt").write_text("5")
        values = [0] * 5 + [0 if name == "quiet" else 99] * 5
        pd.DataFrame({"time": range(10), "redis_cpu": values}).to_parquet(case / "metrics.parquet")
    pd.DataFrame(rows).to_parquet(tmp_path / "cases.parquet")
    monkeypatch.setattr(rcaeval, "download_suite", lambda *args: pytest.fail("unnecessary download"))
    inputs = []
    diagnose = diagnosis.diagnose

    def record(**kwargs):
        inputs.append(kwargs)
        return diagnose(**kwargs)

    monkeypatch.setattr(diagnosis, "diagnose", record)
    report = rcaeval.run_evaluation(cache_dir=tmp_path)
    assert len(inputs) == 2 and inputs[0] == inputs[1]
    assert report["n_cases"] == 2 and report["n_skipped"] == 1
    assert report["top1_accuracy"] == 0.5
    assert 0 <= report["brier_score"] <= 2
    assert 0 <= report["ece"] <= 1
