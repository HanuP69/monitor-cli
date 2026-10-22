"""Anomaly detection.

Combines the robust statistics in `nexus_core.stats` into a single verdict
that the monitoring daemon and the diagnosis engine both consume.

The important design decision here is what counts as an anomaly:

    A z-score alone is NOT sufficient.

On a flat signal the dispersion is zero, so any deviation produces an
unbounded z-score. The legacy engine turned a 30 % deviation on a flat
baseline of 10 into z = 6.0 and reported it as a 6-sigma anomaly. Here a
verdict requires *both* a statistical breach and a material absolute
deviation, so a flat signal only fires when the deviation is real.

The detector also distinguishes a **spike** (a transient excursion) from a
**level shift** (the baseline actually moved). Only the second justifies
re-baselining; the first must not dilute the evidence of the anomaly that
is being investigated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from .stats import EwmaBaseline, RobustBaseline, ZScore, change_points, ewma_control_limit

__all__ = ["Direction", "Verdict", "AnomalyDetector"]


class Direction:
    UP = "up"
    DOWN = "down"
    FLAT = "flat"


@dataclass
class Verdict:
    """The outcome of scoring one observation."""

    is_anomaly: bool
    direction: str
    z: float
    baseline: float
    sigma: float
    deviation: float
    reason: str
    usable: bool = True
    level_shift: bool = False

    def as_dict(self) -> dict:
        return {
            "is_anomaly": self.is_anomaly,
            "direction": self.direction,
            "z": round(self.z, 4),
            "baseline": round(self.baseline, 4),
            "sigma": round(self.sigma, 6),
            "deviation": round(self.deviation, 4),
            "reason": self.reason,
            "usable": self.usable,
            "level_shift": self.level_shift,
        }


@dataclass
class AnomalyDetector:
    """Scores a metric stream and decides when it is anomalous.

    Configuration comes from the topology manifest, never from hardcoded
    constants in the detector — the legacy engine breached a `memory_mb`
    metric at 85 (a threshold written for a percentage and applied to a
    byte count).
    """

    sigma_threshold: float = 3.0
    min_samples: int = 5
    min_abs_deviation: float = 0.0
    min_sigma: float = 0.0
    window: int = 60
    alpha: float = 0.3
    change_point_threshold: float = 5.0

    robust: RobustBaseline = field(init=False)
    ewma_baseline: EwmaBaseline = field(init=False)

    def __post_init__(self) -> None:
        self.robust = RobustBaseline(
            window=self.window,
            min_samples=self.min_samples,
            min_sigma=self.min_sigma,
        )
        self.ewma_baseline = EwmaBaseline(
            alpha=self.alpha,
            min_samples=self.min_samples,
            min_sigma=self.min_sigma,
        )

    def _direction(self, deviation: float) -> str:
        if deviation > 0:
            return Direction.UP
        if deviation < 0:
            return Direction.DOWN
        return Direction.FLAT

    def observe(self, value: float) -> Verdict:
        """Score `value` and fold it into the baseline."""
        robust_result = self.robust.observe(value)
        ewma_result = self.ewma_baseline.observe(value)

        return self._verdict(robust_result, ewma_result, value)

    def score(self, value: float) -> Verdict:
        """Score `value` without folding it in."""
        robust_result = self.robust.score(value)
        ewma_result = ZScore(
            z=0.0,
            baseline=self.ewma_baseline.mean,
            sigma=self.ewma_baseline.sigma,
            deviation=value - self.ewma_baseline.mean,
            samples=self.ewma_baseline.count,
            usable=self.ewma_baseline.count >= self.ewma_baseline.min_samples,
        )
        return self._verdict(robust_result, ewma_result, value)

    def _verdict(self, robust_result: ZScore, ewma_result: ZScore, value: float) -> Verdict:
        direction = self._direction(robust_result.deviation)

        # Two distinct kinds of "not usable":
        #   - not enough history: there is no baseline at all, so there is
        #     no evidence either way;
        #   - a flat window: the dispersion is zero, so the *statistical*
        #     test is undefined — but a large absolute deviation is still
        #     meaningful, and must not be swallowed.
        if robust_result.samples < self.min_samples:
            return Verdict(
                is_anomaly=False,
                direction=direction,
                z=0.0,
                baseline=robust_result.baseline,
                sigma=robust_result.sigma,
                deviation=robust_result.deviation,
                reason=(
                    f"insufficient history for a baseline "
                    f"({robust_result.samples}/{self.min_samples} samples)"
                ),
                usable=False,
            )

        # A deviation of exactly zero is never material, whatever the
        # threshold is: a flat signal that has not moved is not a fault.
        # Without this, a metric with a constant value raises an incident on
        # every single sample.
        material = (
            abs(robust_result.deviation) > 0
            and abs(robust_result.deviation) >= self.min_abs_deviation
        )

        if not robust_result.usable:
            # Flat window. The z-score is undefined, so the absolute deviation
            # is the only usable evidence — and it must be MATERIAL, not just
            # nonzero. A 5 MB wobble on a 21 MB heap is not a leak; it is
            # the process doing normal work.
            #
            # The threshold is the larger of the configured floor and half
            # the baseline magnitude. The latter is what makes a flat window
            # conservative rather than trigger-happy.
            flat_threshold = max(
                self.min_abs_deviation,
                abs(robust_result.baseline) * 0.5,
            )
            # A deviation of exactly zero is never material, even if the
            # threshold is zero: a signal that has not moved is not a fault.
            material = (
                abs(robust_result.deviation) > 0
                and abs(robust_result.deviation) >= flat_threshold
            )

            if material:
                return Verdict(
                    is_anomaly=True,
                    direction=direction,
                    z=0.0,
                    baseline=robust_result.baseline,
                    sigma=0.0,
                    deviation=robust_result.deviation,
                    reason=(
                        f"the baseline window is flat (dispersion undefined) but the "
                        f"deviation {robust_result.deviation:+.4g} exceeds the "
                        f"material threshold {flat_threshold:.4g}"
                    ),
                    usable=True,
                )
            return Verdict(
                is_anomaly=False,
                direction=direction,
                z=0.0,
                baseline=robust_result.baseline,
                sigma=0.0,
                deviation=robust_result.deviation,
                reason=(
                    f"the baseline window is flat (dispersion undefined) and the "
                    f"deviation {robust_result.deviation:+.4g} is below the "
                    f"material threshold {flat_threshold:.4g}"
                ),
                usable=False,
            )

        # Both a statistical breach and a material absolute deviation.
        statistical = abs(robust_result.z) >= self.sigma_threshold

        # The EWMA control limit is the second opinion: it is slower to
        # react but much less prone to firing on a single outlier.
        limit = ewma_control_limit(
            max(ewma_result.sigma, self.min_sigma), ewma_result.samples, self.alpha
        )
        ewma_breach = limit > 0 and abs(ewma_result.deviation) > limit

        if statistical and material:
            reason = (
                f"robust z={robust_result.z:.2f} over a median baseline of "
                f"{robust_result.baseline:.4g} (sigma={robust_result.sigma:.4g}), "
                f"deviation {robust_result.deviation:+.4g}"
            )
            if ewma_breach:
                reason += "; confirmed by the EWMA control limit"
            return Verdict(
                is_anomaly=True,
                direction=direction,
                z=robust_result.z,
                baseline=robust_result.baseline,
                sigma=robust_result.sigma,
                deviation=robust_result.deviation,
                reason=reason,
                usable=True,
            )

        if statistical and not material:
            return Verdict(
                is_anomaly=False,
                direction=direction,
                z=robust_result.z,
                baseline=robust_result.baseline,
                sigma=robust_result.sigma,
                deviation=robust_result.deviation,
                reason=(
                    f"statistically distinguishable (z={robust_result.z:.2f}) but the "
                    f"deviation {robust_result.deviation:+.4g} is below the material "
                    f"threshold {self.min_abs_deviation:.4g}; the baseline is flat"
                ),
                usable=True,
            )

        return Verdict(
            is_anomaly=False,
            direction=direction,
            z=robust_result.z,
            baseline=robust_result.baseline,
            sigma=robust_result.sigma,
            deviation=robust_result.deviation,
            reason=f"within tolerance (z={robust_result.z:.2f})",
            usable=True,
        )

    def detect_level_shift(self, series: Sequence[float]) -> bool:
        """Has the baseline itself moved?

        A level shift means the signal changed regime, and the old baseline
        should be retired rather than carried forward — otherwise every
        subsequent sample looks anomalous.
        """
        points = change_points(
            list(series),
            threshold=self.change_point_threshold,
            min_segment=max(self.min_samples, 3),
        )
        return bool(points)

    def reset(self) -> None:
        self.robust.reset()
        self.ewma_baseline = EwmaBaseline(
            alpha=self.alpha,
            min_samples=self.min_samples,
            min_sigma=self.min_sigma,
        )
