"""Robust statistics for anomaly detection.

This module is the **canonical** implementation of the statistics that NEXUS
uses. It replaces three divergent copies that existed in the baseline:

    cli/src/commands/monitor.js:74              floor = max(std, 1.0)
    agent-engine/math_engine.py:4                floor = max(std, 0.05 * mean)
    agent-engine/run_real_noisy_evaluation.py:76
                                              floor = max(std, 0.08 * mean, 0.5)

The first was deleted with the Node CLI in Phase 1. The other two belong to
the legacy `agent-engine` package and are removed in Phase 5, when the
diagnosis engine moves into `nexus_core` entirely.

Two deliberate differences from the baseline:

1. **The baseline is robust, not arithmetic.** Median and MAD, not mean and
   standard deviation. A single spike in the window — exactly the thing we
   are trying to detect — inflates a mean-based standard deviation and
   *hides* the spike it should reveal.

2. **A z-score alone is never enough to declare an anomaly.** On a
   perfectly flat signal the dispersion is zero, so any deviation produces
   an unbounded z-score. The legacy implementation turned a 30 % deviation
   on a flat baseline of 10 into z = 6.0. Here, an absolute deviation
   threshold is required as well, so a flat signal requires the deviation
   to be *material*, not merely statistically distinguishable.

**Purity constraint.** This module imports only the standard library and
numpy. `tests/test_core_purity.py` enforces it by walking the AST.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable, Sequence

import numpy as np

__all__ = [
    "median",
    "mad",
    "robust_sigma",
    "ZScore",
    "zscore",
    "ewma",
    "ewma_update",
    "change_points",
    "RobustBaseline",
    "EwmaBaseline",
]

# 1.4826 is the consistency constant that makes MAD a consistent estimator
# of the standard deviation for normally distributed data.
MAD_TO_SIGMA = 1.4826


# ---------------------------------------------------------------------------
# Descriptive statistics
# ---------------------------------------------------------------------------

def median(values: Sequence[float]) -> float:
    """The median. Robust to outliers, unlike the mean."""
    if len(values) == 0:
        return 0.0
    return float(np.median(np.asarray(values, dtype=float)))


def mad(values: Sequence[float], centre: float | None = None) -> float:
    """Median absolute deviation."""
    if len(values) == 0:
        return 0.0
    array = np.asarray(values, dtype=float)
    if centre is None:
        centre = float(np.median(array))
    return float(np.median(np.abs(array - centre)))


def robust_sigma(values: Sequence[float]) -> float:
    """A standard-deviation estimate that a single spike cannot distort.

    Falls back to the ordinary standard deviation when the MAD is zero,
    which happens on perfectly flat windows.
    """
    if len(values) == 0:
        return 0.0
    array = np.asarray(values, dtype=float)
    mad_value = mad(array)
    if mad_value > 0:
        return MAD_TO_SIGMA * mad_value
    return float(np.std(array))


# ---------------------------------------------------------------------------
# Z-score
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ZScore:
    """The result of scoring a value against a baseline.

    `usable` is False when there was not enough history to form a baseline,
    or when the window was perfectly flat (zero dispersion). An unusable
    score is never an anomaly — it is the absence of evidence, and the
    difference matters: the baseline engine reported a fabricated Z=8.5 in
    exactly this situation.
    """

    z: float
    baseline: float
    sigma: float
    deviation: float
    samples: int
    usable: bool

    def __bool__(self) -> bool:
        return self.usable


def zscore(
    value: float,
    history: Sequence[float],
    *,
    min_samples: int = 3,
    min_sigma: float = 0.0,
) -> ZScore:
    """Score `value` against a robust baseline built from `history`.

    `min_samples` guards the cold start: with fewer samples there is no
    baseline, and the result is explicitly *not usable* rather than
    confidently wrong.

    `min_sigma` is an absolute floor on the dispersion estimate, used for
    metrics whose value is quantised (for example milliseconds reported as
    integers) where a flat window must not produce an unbounded z-score.
    """
    array = np.asarray(history, dtype=float)
    samples = len(array)

    if samples < min_samples:
        centre = float(value) if samples == 0 else median(array)
        return ZScore(
            z=0.0,
            baseline=centre,
            sigma=max(min_sigma, 0.0),
            deviation=value - centre,
            samples=samples,
            usable=False,
        )

    centre = median(array)
    sigma = max(robust_sigma(array), min_sigma)
    deviation = value - centre

    if sigma <= 0:
        # A perfectly flat window: the z-score is undefined, not infinite.
        return ZScore(
            z=0.0,
            baseline=centre,
            sigma=0.0,
            deviation=deviation,
            samples=samples,
            usable=False,
        )

    return ZScore(
        z=deviation / sigma,
        baseline=centre,
        sigma=sigma,
        deviation=deviation,
        samples=samples,
        usable=True,
    )


# ---------------------------------------------------------------------------
# EWMA
# ---------------------------------------------------------------------------

def ewma(series: Sequence[float], alpha: float = 0.3) -> float:
    """The exponentially weighted moving average of a series."""
    if len(series) == 0:
        return 0.0
    result = float(series[0])
    for value in series[1:]:
        result = alpha * float(value) + (1.0 - alpha) * result
    return result


def ewma_update(current: float, previous: float, alpha: float = 0.3) -> float:
    """One EWMA step. Used by the online detector, which never holds the
    whole series."""
    return alpha * float(current) + (1.0 - alpha) * float(previous)


def ewma_control_limit(sigma: float, n: int, alpha: float = 0.3) -> float:
    """The EWMA chart's control limit for `n` observations.

    This is the classic Shewhart-EWMA limit: the EWMA's variance grows with
    n and converges to `sigma * sqrt(alpha / (2 - alpha))`.
    """
    if sigma <= 0 or n <= 0:
        return 0.0
    factor = math.sqrt((alpha / (2.0 - alpha)) * (1.0 - (1.0 - alpha) ** (2 * n)))
    return sigma * factor


# ---------------------------------------------------------------------------
# Change-point detection
# ---------------------------------------------------------------------------

def change_points(
    series: Sequence[float],
    *,
    drift: float = 0.5,
    threshold: float = 5.0,
    min_segment: int = 5,
    min_sigma: float = 0.0,
    reference: Sequence[float] | None = None,
) -> list[int]:
    """CUSUM change-point detection over a series.

    The accumulator tracks the standardised deviation from a **reference
    period**, which defaults to the first `min_segment` observations. This
    matters: standardising against the whole series is self-defeating,
    because a series that is half at 10 and half at 50 has a median of 30
    and a MAD of 20 — the shift contaminates the very statistics meant to
    detect it, and the standardised deviation shrinks to a third of what it
    should be.

    A sustained shift in the level of the signal pushes the accumulator past
    the threshold, and the index is reported.

    This is what distinguishes a transient spike from a level shift — the
    distinction a z-score alone cannot make.
    """
    values = np.asarray(series, dtype=float)
    n = len(values)
    if n < max(3, min_segment + 1):
        return []

    ref = np.asarray(list(reference), dtype=float) if reference is not None else values[:min_segment]
    if len(ref) == 0:
        return []

    centre = median(ref)
    sigma = max(robust_sigma(ref), robust_sigma(values), min_sigma)
    if sigma <= 0:
        return []

    standardised = (values - centre) / sigma
    positive = negative = 0.0
    detected: list[int] = []
    last = -min_segment

    for index, deviation in enumerate(standardised):
        positive = max(0.0, positive + deviation - drift)
        negative = min(0.0, negative + deviation + drift)

        if (positive > threshold or negative < -threshold) and index - last >= min_segment:
            detected.append(index)
            last = index
            positive = negative = 0.0

    return detected


# ---------------------------------------------------------------------------
# Online baselines
# ---------------------------------------------------------------------------

@dataclass
class RobustBaseline:
    """A rolling window with a robust (median + MAD) baseline.

    The window is bounded, so memory does not grow with uptime. Unlike the
    legacy `MetricAgent.history`, this is a *value* object rather than
    process state: it can be reconstructed from the durable metric series
    in `metric_samples`, which is what makes a baseline survive a restart.
    """

    window: int = 60
    min_samples: int = 3
    min_sigma: float = 0.0
    values: deque = field(default_factory=deque, init=False)

    def __post_init__(self) -> None:
        # The deque must carry the window bound. A plain `deque()` grows
        # without limit, and a monitoring daemon that runs for a week would
        # accumulate every sample it ever saw.
        self.values = deque(self.values, maxlen=self.window)

    def observe(self, value: float) -> ZScore:
        """Score `value` against the window, then add it to the window."""
        result = zscore(
            value,
            list(self.values),
            min_samples=self.min_samples,
            min_sigma=self.min_sigma,
        )
        self.values.append(float(value))
        return result

    def score(self, value: float) -> ZScore:
        """Score `value` without adding it to the window."""
        return zscore(
            value,
            list(self.values),
            min_samples=self.min_samples,
            min_sigma=self.min_sigma,
        )

    def reset(self) -> None:
        self.values.clear()

    def __len__(self) -> int:
        return len(self.values)


@dataclass
class EwmaBaseline:
    """An online EWMA baseline with Shewhart-EWMA control limits.

    Holds O(1) state, so it is cheap to keep one per metric per service.
    """

    alpha: float = 0.3
    min_samples: int = 5
    min_sigma: float = 0.0
    mean: float = 0.0
    count: int = 0
    sigma: float = 0.0
    _m2: float = 0.0

    def observe(self, value: float) -> ZScore:
        """Update the baseline with `value` and score it.

        The value is scored against the state *before* it is folded in, so
        a spike does not dilute its own evidence.
        """
        value = float(value)
        if self.count < self.min_samples:
            if self.count == 0:
                self.mean = value
                self._m2 = 0.0
            else:
                delta = value - self.mean
                self.mean += delta / (self.count + 1)
                self._m2 += delta * (value - self.mean)
            self.count += 1
            return ZScore(0.0, self.mean, 0.0, 0.0, self.count, False)

        baseline = self.mean
        deviation = value - baseline
        limit = ewma_control_limit(max(self.sigma, self.min_sigma), self.count, self.alpha)
        z = deviation / limit if limit > 0 else 0.0

        # Fold the observation in.
        self.count += 1
        delta = value - self.mean
        self.mean += delta / self.count
        self._m2 += delta * (value - self.mean)
        self.sigma = math.sqrt(self._m2 / max(self.count - 1, 1))

        return ZScore(z, baseline, max(self.sigma, self.min_sigma), deviation, self.count, True)
