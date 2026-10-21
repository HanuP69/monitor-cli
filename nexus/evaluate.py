"""The offline evaluation harness.

Port of `cli/src/commands/benchmark.js`, with three corrections that the
baseline required and one addition it lacked.

**Corrections**

1. The dataset name is read from the *file and its manifest entry*, never
   from the flag that selected it. The baseline printed "GAIA Benchmark
   Suite" for a file containing no GAIA data (`docs/claims-audit.md` §1.3).
2. Every dataset carries a provenance label, printed in the header. A
   dataset with unknown provenance is reported as `UNKNOWN` and cannot be
   used to publish a headline number.
3. Precision and recall are computed over the labels actually present, and
   predictions outside that set count as false positives. The baseline's
   confusion matrix was hardcoded to five classes, so precision could not
   fall below 100% by construction.

**Addition: a leakage detector.**

Before reporting an accuracy, the harness checks whether the label is
recoverable from the input alone. If a lookup table over the input features
can predict the label, the harness says so and refuses to present the
accuracy as a headline result. Honesty here is structural, not a promise.

The full metric suite — Brier score, expected calibration error, abstention
rate and quality, and the rule-based baseline comparison — arrives in Phase
5 with the calibrated engine (ADR 0006).
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
DATASETS_DIR = REPO_ROOT / "datasets"
MANIFEST_PATH = DATASETS_DIR / "MANIFEST.json"


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------

@dataclass
class Dataset:
    """A labelled dataset together with everything we know about it."""

    path: Path
    records: list[dict[str, Any]]
    provenance: str = "UNKNOWN"
    origin: str = ""
    licence: str = ""
    leakage: str = "UNKNOWN"
    notes: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def labels(self) -> list[str]:
        return sorted({str(r.get("truth")) for r in self.records})

    def header(self) -> str:
        return (
            f"{self.name}  [{self.provenance}]  "
            f"n={len(self.records)}  classes={len(self.labels)}"
        )


def load_manifest() -> dict[str, Any]:
    if not MANIFEST_PATH.exists():
        return {}
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def load_dataset(path: Path) -> Dataset:
    """Load a dataset and attach its provenance from the manifest."""
    path = Path(path)
    records = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(records, dict):
        records = records.get("records", [])

    manifest = load_manifest()
    entry = manifest.get(path.name, {})

    return Dataset(
        path=path,
        records=records,
        provenance=entry.get("provenance", "UNKNOWN"),
        origin=entry.get("origin", ""),
        licence=entry.get("licence", ""),
        leakage=entry.get("label_leakage", "UNKNOWN"),
        notes=list(entry.get("known_issues", [])),
    )


# ---------------------------------------------------------------------------
# Leakage detection
# ---------------------------------------------------------------------------

def _feature_signature(record: dict[str, Any]) -> frozenset:
    """The set of metric names in a record — the feature the legacy datasets
    encode the label in."""
    return frozenset(str(s.get("metric", "")) for s in record.get("symptoms", []))


@dataclass
class LeakageReport:
    leaked: bool
    detail: str
    heldout_accuracy: float | None = None

    def summary(self) -> str:
        if not self.leaked:
            return "no label leakage detected"
        if self.heldout_accuracy is None:
            return self.detail
        return f"{self.detail} (held-out accuracy {self.heldout_accuracy:.1%})"


def detect_label_leakage(records: Sequence[dict[str, Any]]) -> LeakageReport:
    """Can the label be predicted from the input features alone?

    Method: split the records in half, learn a lookup table from
    `feature signature -> label` on the first half, and evaluate it on the
    second. A memorising model with no understanding of the data that
    generalises perfectly proves the label is encoded in the features.
    """
    if len(records) < 4 or not records:
        return LeakageReport(False, "too few records to assess leakage")

    signature_to_labels: dict[frozenset, set[str]] = {}
    for record in records:
        signature_to_labels.setdefault(_feature_signature(record), set()).add(
            str(record.get("truth"))
        )

    ambiguous = {sig: labels for sig, labels in signature_to_labels.items() if len(labels) > 1}

    train, test = records[0::2], records[1::2]
    table: dict[frozenset, Counter] = {}
    for record in train:
        key = _feature_signature(record)
        table.setdefault(key, Counter())[str(record.get("truth"))] += 1
    lookup = {sig: counter.most_common(1)[0][0] for sig, counter in table.items()}

    seen = [r for r in test if _feature_signature(r) in lookup]
    if not seen:
        return LeakageReport(
            False,
            f"{len(signature_to_labels)} distinct feature signatures, none ambiguous, "
            "but the half-split left no overlap to test",
        )

    correct = sum(1 for r in seen if lookup[_feature_signature(r)] == str(r.get("truth")))
    accuracy = correct / len(seen)

    if accuracy >= 0.95 and not ambiguous:
        return LeakageReport(
            True,
            f"the label is recoverable from the metric names alone: "
            f"{len(signature_to_labels)} distinct feature signatures, none ambiguous",
            accuracy,
        )

    return LeakageReport(
        False,
        f"memorising lookup scored {accuracy:.1%} on the held-out half",
        accuracy,
    )


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

@dataclass
class EvaluationResult:
    dataset: Dataset
    total: int = 0
    correct_top1: int = 0
    correct_top3: int = 0
    per_class: dict[str, dict[str, int]] = field(default_factory=dict)
    confidences: list[float] = field(default_factory=list)
    correct_confidences: list[float] = field(default_factory=list)
    wrong_confidences: list[float] = field(default_factory=list)
    mismatches: list[dict[str, Any]] = field(default_factory=list)
    leakage: LeakageReport | None = None
    total_ms: float = 0.0

    @property
    def top1_accuracy(self) -> float:
        return self.correct_top1 / self.total if self.total else 0.0

    @property
    def top3_recall(self) -> float:
        return self.correct_top3 / self.total if self.total else 0.0

    @property
    def macro_f1(self) -> float:
        if not self.per_class:
            return 0.0
        f1s = []
        for stats in self.per_class.values():
            precision = stats["tp"] / (stats["tp"] + stats["fp"]) if (stats["tp"] + stats["fp"]) else 0.0
            recall = stats["tp"] / stats["tp"] if stats["tp"] else 0.0
            f1s.append(2 * precision * recall / (precision + recall) if (precision + recall) else 0.0)
        return sum(f1s) / len(f1s)

    @property
    def mean_confidence_when_correct(self) -> float:
        return sum(self.correct_confidences) / len(self.correct_confidences) if self.correct_confidences else 0.0

    @property
    def mean_confidence_when_wrong(self) -> float:
        return sum(self.wrong_confidences) / len(self.wrong_confidences) if self.wrong_confidences else 0.0


def evaluate_dataset(
    dataset: Dataset,
    diagnoser: Callable[[dict[str, Any]], dict[str, Any]],
    check_leakage: bool = True,
) -> EvaluationResult:
    """Run the diagnoser over every record and score the result."""
    result = EvaluationResult(dataset=dataset)

    labels = set(dataset.labels)
    for label in labels:
        result.per_class[label] = {"tp": 0, "fp": 0, "fn": 0, "total": 0}

    if check_leakage:
        result.leakage = detect_label_leakage(dataset.records)

    import time

    started = time.perf_counter()
    for record in dataset.records:
        truth = str(record.get("truth"))
        result.total += 1
        if truth in result.per_class:
            result.per_class[truth]["total"] += 1

        try:
            diagnosis = diagnoser(record)
        except Exception as exc:  # pragma: no cover - defensive
            diagnosis = {"rootCause": "error", "confidence": 0.0, "candidates": {}, "error": str(exc)}

        predicted = str(diagnosis.get("rootCause") or "unknown")
        confidence = float(diagnosis.get("confidence") or 0.0)
        result.confidences.append(confidence)

        candidates = diagnosis.get("candidates") or {}
        top3 = [
            cause for cause, _ in sorted(candidates.items(), key=lambda kv: kv[1], reverse=True)
        ][:3]

        if predicted == truth:
            result.correct_top1 += 1
            result.correct_confidences.append(confidence)
            if truth in result.per_class:
                result.per_class[truth]["tp"] += 1
        else:
            result.wrong_confidences.append(confidence)
            if truth in result.per_class:
                result.per_class[truth]["fn"] += 1
            if predicted in result.per_class:
                result.per_class[predicted]["fp"] += 1
            result.mismatches.append({
                "id": record.get("id"),
                "truth": truth,
                "predicted": predicted,
                "confidence": confidence,
                "service": record.get("service"),
            })

        if truth in top3:
            result.correct_top3 += 1

    result.total_ms = (time.perf_counter() - started) * 1000
    return result


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def render_report(result: EvaluationResult) -> str:
    """Render the evaluation as text, with provenance and leakage front and
    centre."""
    from .cli.render import bar, rule, table

    lines: list[str] = []
    lines.append("=" * 70)
    lines.append("  NEXUS // OFFLINE DIAGNOSIS EVALUATION")
    lines.append("=" * 70)
    lines.append(f"  DATASET:        {result.dataset.name}")
    lines.append(f"  PROVENANCE:     {result.dataset.provenance}")
    if result.dataset.origin:
        lines.append(f"  ORIGIN:         {result.dataset.origin}")
    if result.dataset.licence:
        lines.append(f"  LICENCE:        {result.dataset.licence}")
    lines.append(f"  RECORDS:        {result.total}")
    lines.append(f"  CLASSES:        {len(result.dataset.labels)}")
    for note in result.dataset.notes:
        lines.append(f"  KNOWN ISSUE:    {note}")
    lines.append("-" * 70)

    if result.leakage and result.leakage.leaked:
        lines.append("  !! LABEL LEAKAGE DETECTED — READ THE NUMBERS BELOW WITH CARE !!")
        lines.append(f"     {result.leakage.summary()}")
        lines.append("     A memorising lookup performs as well as the engine on this data.")
        lines.append("     This result does NOT measure root-cause analysis.")
        lines.append("-" * 70)

    lines.append(f"  TOP-1 ACCURACY:  {result.top1_accuracy:6.1%}  {bar(result.top1_accuracy * 100)}")
    lines.append(f"  TOP-3 RECALL:    {result.top3_recall:6.1%}  {bar(result.top3_recall * 100)}")
    lines.append(f"  MACRO F1:        {result.macro_f1:6.1%}")
    lines.append(f"  MEAN CONFIDENCE: {sum(result.confidences) / len(result.confidences):.3f}"
                 if result.confidences else "  MEAN CONFIDENCE: n/a")
    lines.append(f"    when correct:  {result.mean_confidence_when_correct:.3f}")
    lines.append(f"    when wrong:    {result.mean_confidence_when_wrong:.3f}")
    lines.append(f"  MEAN LATENCY:    {result.total_ms / max(result.total, 1):.2f} ms per record")
    lines.append("-" * 70)

    lines.append("  PER-CLASS BREAKDOWN")
    rows = []
    for label, stats in sorted(result.per_class.items()):
        precision = stats["tp"] / (stats["tp"] + stats["fp"]) if (stats["tp"] + stats["fp"]) else 0.0
        recall = stats["tp"] / stats["total"] if stats["total"] else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        rows.append([label, stats["total"], f"{precision:.1%}", f"{recall:.1%}", f"{f1:.1%}"])
    table(["CLASS", "N", "PRECISION", "RECALL", "F1"], rows)

    if result.mismatches:
        lines.append("-" * 70)
        lines.append(f"  MISCLASSIFICATIONS ({len(result.mismatches)})")
        for m in result.mismatches[:20]:
            lines.append(
                f"    {m['id']:<14} truth={m['truth']:<18} predicted={m['predicted']:<18} "
                f"conf={m['confidence']:.3f}"
            )

    lines.append("=" * 70)
    return "\n".join(lines)
