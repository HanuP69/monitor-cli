"""Calibration and evaluation metrics.

The point of this module is to answer a question accuracy cannot: **when
the engine says it is 80 % confident, is it right 80 % of the time?**

An uncalibrated confidence is worse than no confidence, because it invites
automation. The baseline engine's softmax produced "99.8 % confident" on
two correlated symptoms about one fault; that number was systematically
overconfident, and it was the number that would have gated automatic
remediation.

## The metrics

| Metric | What it answers |
| --- | --- |
| Top-1 accuracy | is the leading hypothesis right? |
| Top-3 recall | is the truth anywhere near the top? |
| Macro F1 | is the performance balanced across classes? |
| Brier score | how far is the posterior from the truth? (lower is better) |
| Expected calibration error | on average, how far is the stated confidence from the observed accuracy? (lower is better) |
| Reliability diagram | the shape of that gap, per confidence bucket |
| Abstention rate | how often does the engine decline to answer? |
| Abstention quality | when it declines, was it right to? |

**Abstention quality** is the one that matters most operationally. An
engine that abstains on the cases it would have got wrong is *useful*; an
engine that abstains at random is not. The metric is: of the cases it
declined, what fraction would it have got wrong anyway? If that is well
above the overall error rate, the abstention is doing work.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

__all__ = [
    "Prediction",
    "brier_score",
    "expected_calibration_error",
    "reliability_diagram",
    "top_k_accuracy",
    "macro_f1",
    "abstention_stats",
    "summarise",
]


@dataclass
class Prediction:
    """One engine's answer to one scenario."""

    candidates: dict[str, float] = field(default_factory=dict)
    truth: str = ""
    abstained: bool = False
    identifier: str = ""

    @property
    def confidence(self) -> float:
        """The engine's stated confidence in its leading hypothesis.

        For an abstaining prediction this is still reported — the point of
        the reliability diagram is to show what the engine *believed*, even
        when it declined to act on it.
        """
        if not self.candidates:
            return 0.0
        return max(self.candidates.values())

    @property
    def top1(self) -> str | None:
        if not self.candidates:
            return None
        return max(self.candidates.items(), key=lambda kv: kv[1])[0]

    @property
    def correct(self) -> bool:
        return self.top1 == self.truth

    @property
    def ranked(self) -> list[str]:
        return [name for name, _ in sorted(self.candidates.items(), key=lambda kv: kv[1], reverse=True)]


# ---------------------------------------------------------------------------
# Accuracy
# ---------------------------------------------------------------------------

def top_k_accuracy(predictions: Sequence[Prediction], k: int = 1) -> float:
    """The fraction of predictions whose truth is within the top k."""
    if not predictions:
        return 0.0
    hits = sum(1 for p in predictions if p.truth in p.ranked[:k])
    return hits / len(predictions)


def macro_f1(predictions: Sequence[Prediction]) -> float:
    """F1 averaged over the classes present.

    A plain accuracy hides a model that is excellent on the common classes
    and useless on the rare ones — which is exactly the failure mode that
    matters for root-cause analysis, where one class dominates.
    """
    labels = sorted({p.truth for p in predictions})
    if not labels:
        return 0.0

    scores = []
    for label in labels:
        true_positive = sum(1 for p in predictions if p.truth == label and p.correct)
        false_positive = sum(1 for p in predictions if p.truth != label and p.top1 == label)
        false_negative = sum(1 for p in predictions if p.truth == label and not p.correct)

        precision = (
            true_positive / (true_positive + false_positive)
            if (true_positive + false_positive) else 0.0
        )
        recall = (
            true_positive / (true_positive + false_negative)
            if (true_positive + false_negative) else 0.0
        )
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        scores.append(f1)
    return sum(scores) / len(scores)


# ---------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------

def brier_score(predictions: Sequence[Prediction], space: Sequence[str] | None = None) -> float:
    """The multi-class Brier score.

    The mean over predictions of the sum of squared differences between the
    posterior and the truth indicator. Lower is better; 0 is perfect and 2
    is the worst possible (uniform confidence on a wrong answer).

    The hypothesis space matters: the score is only comparable between
    engines if they are scored over the same set. When it is not given, the
    union of the engines' own spaces is used, which is the fairest
    available comparison.
    """
    if not predictions:
        return 0.0

    if space is None:
        union: set[str] = set()
        for p in predictions:
            union |= set(p.candidates)
        space = sorted(union)
    space = list(space)

    total = 0.0
    for prediction in predictions:
        for hypothesis in space:
            p = prediction.candidates.get(hypothesis, 0.0)
            y = 1.0 if hypothesis == prediction.truth else 0.0
            total += (p - y) ** 2
    return total / len(predictions)


def reliability_diagram(
    predictions: Sequence[Prediction],
    bins: int = 10,
) -> list[dict[str, Any]]:
    """Bucket the predictions by stated confidence.

    Each bucket reports how many predictions fell in it, the mean stated
    confidence, and the observed accuracy. A perfectly calibrated engine
    has the two lines on top of each other.
    """
    buckets: list[dict[str, Any]] = [
        {"lower": i / bins, "upper": (i + 1) / bins, "count": 0, "sum_confidence": 0.0,
         "correct": 0, "mean_confidence": 0.0, "accuracy": 0.0}
        for i in range(bins)
    ]

    for prediction in predictions:
        confidence = prediction.confidence
        index = min(bins - 1, max(0, int(confidence * bins)))
        bucket = buckets[index]
        bucket["count"] += 1
        bucket["sum_confidence"] += confidence
        if prediction.correct:
            bucket["correct"] += 1

    for bucket in buckets:
        if bucket["count"]:
            bucket["mean_confidence"] = bucket["sum_confidence"] / bucket["count"]
            bucket["accuracy"] = bucket["correct"] / bucket["count"]
    return buckets


def expected_calibration_error(
    predictions: Sequence[Prediction],
    bins: int = 10,
) -> tuple[float, list[dict[str, Any]]]:
    """The average gap between stated confidence and observed accuracy,
    weighted by how many predictions fall in each bucket."""
    diagram = reliability_diagram(predictions, bins)
    total = sum(b["count"] for b in diagram)
    if not total:
        return 0.0, diagram

    error = sum(
        b["count"] * abs(b["mean_confidence"] - b["accuracy"])
        for b in diagram if b["count"]
    ) / total
    return error, diagram


# ---------------------------------------------------------------------------
# Abstention
# ---------------------------------------------------------------------------

def abstention_stats(predictions: Sequence[Prediction]) -> dict[str, Any]:
    """How often the engine declines, and whether declining was right.

    `selective_accuracy` is the accuracy over the predictions it did answer.
    `abstained_would_have_been_wrong` is the fraction of abstentions where
    the leading hypothesis was not the truth — the higher, the better the
    abstention is discriminating.
    """
    if not predictions:
        return {
            "count": 0, "abstained": 0, "abstention_rate": 0.0,
            "selective_accuracy": 0.0, "abstained_would_have_been_wrong": 0.0,
            "overall_accuracy": 0.0,
        }

    abstained = [p for p in predictions if p.abstained]
    answered = [p for p in predictions if not p.abstained]

    would_be_wrong = sum(1 for p in abstained if not p.correct)

    return {
        "count": len(predictions),
        "abstained": len(abstained),
        "abstention_rate": len(abstained) / len(predictions),
        "selective_accuracy": (
            sum(1 for p in answered if p.correct) / len(answered) if answered else 0.0
        ),
        "abstained_would_have_been_wrong": (
            would_be_wrong / len(abstained) if abstained else 0.0
        ),
        "overall_accuracy": sum(1 for p in predictions if p.correct) / len(predictions),
    }


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

def wilson_interval(hits: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion.

    Returns (lower, upper) at ~95% confidence by default. Used for
    reporting accuracy on a finite case set honestly.
    """
    if n <= 0:
        return (0.0, 1.0)
    p = hits / n
    denom = 1.0 + z * z / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((centre - half) / denom, (centre + half) / denom)


def summarise(
    predictions: Sequence[Prediction],
    space: Sequence[str] | None = None,
    bins: int = 10,
) -> dict[str, Any]:
    """Every metric for one engine, in one place."""
    error, diagram = expected_calibration_error(predictions, bins)
    hits = sum(1 for p in predictions if p.correct)
    ci_low, ci_high = wilson_interval(hits, len(predictions))
    return {
        "count": len(predictions),
        "top1_accuracy": top_k_accuracy(predictions, 1),
        "top1_wilson_ci": [round(ci_low, 4), round(ci_high, 4)],
        "top3_recall": top_k_accuracy(predictions, 3),
        "macro_f1": macro_f1(predictions),
        "brier_score": brier_score(predictions, space),
        "expected_calibration_error": error,
        "reliability_diagram": diagram,
        "abstention": abstention_stats(predictions),
    }
