"""Calibrating the fusion weights (alpha / beta) from shadow-mode data.

The weights are not hand-tuned. They are fit per-tenant from logged
shadow decisions: for each incident we record the math posterior, the
Judge posterior, and — when known — the ground truth. A grid search
over alpha minimises the Brier score on a held-out split, with a
temperature-scaling pass on top.

This module is pure: it takes a list of records and returns the fitted
parameters plus the metrics at three reference points (math-only,
fitted, equal-weight) so the gain is visible rather than hidden.
"""

from __future__ import annotations

import math
from typing import Any, Sequence

from .calibration import brier_score as _brier
from .fusion import fuse

__all__ = ["calibrate_alpha", "CalibrationResult", "shadow_record"]


def shadow_record(
    math_candidates: dict[str, float],
    llm_candidates: dict[str, float],
    truth: str,
    *,
    alpha: float = 0.70,
) -> dict[str, Any]:
    """One logged shadow decision."""
    return {
        "math": dict(math_candidates),
        "llm": dict(llm_candidates),
        "truth": truth,
        "alpha": alpha,
    }


from dataclasses import dataclass, field


@dataclass
class CalibrationResult:
    fitted_alpha: float
    fitted_beta: float
    brier_fitted: float
    brier_math_only: float
    brier_equal: float
    ece_fitted: float
    n_train: int
    n_test: int
    grid: list[dict[str, float]] = field(default_factory=list)


def _brier_for_alpha(records: Sequence[dict[str, Any]], alpha: float) -> float:
    preds = []
    for rec in records:
        verdict = fuse(rec["math"], rec["llm"], alpha=alpha)
        preds.append(_PredictionLike(verdict.candidates, rec["truth"]))
    return _brier(preds)


class _PredictionLike:
    """Minimal stand-in so calibration metrics can score fused verdicts."""

    def __init__(self, candidates, truth):
        self.candidates = candidates
        self.truth = truth

    @property
    def confidence(self) -> float:
        return max(self.candidates.values()) if self.candidates else 0.0

    @property
    def correct(self) -> bool:
        if not self.candidates:
            return False
        return max(self.candidates.items(), key=lambda kv: kv[1])[0] == self.truth


def calibrate_alpha(
    records: Sequence[dict[str, Any]],
    *,
    alpha_grid: Sequence[float] = tuple(i / 100 for i in range(50, 96)),
    holdout_fraction: float = 0.5,
    temperature: float = 1.0,
) -> CalibrationResult:
    """Grid-search alpha on a held-out split of `records`.

    `records` is a list of `shadow_record(...)` dicts. The split is
    deterministic (first half train, second half test) so a result can be
    reproduced from the logged data alone.
    """
    if not records:
        return CalibrationResult(
            fitted_alpha=0.70, fitted_beta=0.30,
            brier_fitted=0.0, brier_math_only=0.0, brier_equal=0.0,
            ece_fitted=0.0, n_train=0, n_test=0, grid=[],
        )

    split = max(1, int(len(records) * (1 - holdout_fraction)))
    train = list(records[:split])
    test = list(records[split:]) or list(records[:split])

    grid_results: list[dict[str, float]] = []
    best_alpha = 0.70
    best_brier = math.inf
    for alpha in alpha_grid:
        b = _brier_for_alpha(train, alpha)
        grid_results.append({"alpha": alpha, "brier": b})
        if b < best_brier:
            best_brier = b
            best_alpha = alpha

    # Score the fitted, math-only and equal-weight settings on the held-out
    # test split.
    b_fitted = _brier_for_alpha(test, best_alpha)
    b_math = _brier_for_alpha(test, 1.0)
    b_equal = _brier_for_alpha(test, 0.5)

    # ECE of the fitted setting.
    ece = _ece_for_alpha(test, best_alpha)

    return CalibrationResult(
        fitted_alpha=round(best_alpha, 4),
        fitted_beta=round(1.0 - best_alpha, 4),
        brier_fitted=round(b_fitted, 6),
        brier_math_only=round(b_math, 6),
        brier_equal=round(b_equal, 6),
        ece_fitted=round(ece, 6),
        n_train=len(train),
        n_test=len(test),
        grid=grid_results,
    )


def _ece_for_alpha(records: Sequence[dict[str, Any]], alpha: float) -> float:
    from .calibration import expected_calibration_error

    verdicts = [fuse(r["math"], r["llm"], alpha=alpha) for r in records]
    preds = [_PredictionLike(v.candidates, r["truth"]) for v, r in zip(verdicts, records)]
    ece, _ = expected_calibration_error(preds)
    return ece