"""The anomaly detector.

The behaviour that matters here is the behaviour that was *wrong* in the
baseline: a z-score alone must never be enough to declare an anomaly.
"""

from __future__ import annotations

import pytest

from nexus_core.anomaly import AnomalyDetector, Direction


def _warm(detector: AnomalyDetector, value: float = 10.0, times: int = 10) -> None:
    for _ in range(times):
        detector.observe(value)


# --------------------------------------------------------------------------
# Insufficient evidence
# --------------------------------------------------------------------------

def test_a_cold_start_is_never_an_anomaly():
    detector = AnomalyDetector(min_samples=5, min_abs_deviation=1.0)
    verdict = detector.observe(1000.0)
    assert verdict.is_anomaly is False
    assert verdict.usable is False
    assert "insufficient history" in verdict.reason


def test_too_few_samples_is_never_an_anomaly():
    detector = AnomalyDetector(min_samples=5, min_abs_deviation=1.0)
    _warm(detector, 10.0, 3)
    verdict = detector.observe(1000.0)
    assert verdict.is_anomaly is False
    assert verdict.usable is False


# --------------------------------------------------------------------------
# The flat-baseline case
# --------------------------------------------------------------------------

def test_a_flat_baseline_with_a_material_deviation_is_an_anomaly():
    """Zero dispersion makes the z-score undefined, not the signal uninteresting.

    A metric sitting at 10 for an hour and then jumping to 60 is an
    anomaly, and the absolute deviation is the only usable evidence.
    """
    detector = AnomalyDetector(sigma_threshold=3.0, min_samples=5, min_abs_deviation=50.0)
    _warm(detector, 10.0, 10)
    verdict = detector.observe(60.0)
    assert verdict.is_anomaly is True
    assert verdict.direction == Direction.UP
    assert "flat" in verdict.reason


def test_a_flat_baseline_with_a_trivial_deviation_is_not_an_anomaly():
    """The mirror image: on a flat signal, a 2 % wobble is noise.

    The legacy engine turned exactly this into a 6-sigma anomaly.
    """
    detector = AnomalyDetector(sigma_threshold=3.0, min_samples=5, min_abs_deviation=50.0)
    _warm(detector, 10.0, 10)
    verdict = detector.observe(12.0)
    assert verdict.is_anomaly is False


def test_a_flat_baseline_spreads_its_own_dispersion():
    """Once the window is no longer flat, the ordinary statistics apply."""
    detector = AnomalyDetector(sigma_threshold=3.0, min_samples=5, min_abs_deviation=50.0)
    for value in (10, 11, 9, 10, 12, 9, 11, 10):
        detector.observe(value)
    verdict = detector.observe(60.0)
    assert verdict.is_anomaly is True
    assert verdict.usable is True
    assert verdict.z > 3.0


# --------------------------------------------------------------------------
# Statistical detection
# --------------------------------------------------------------------------

def test_a_spike_on_a_noisy_baseline_is_an_anomaly():
    detector = AnomalyDetector(sigma_threshold=3.0, min_samples=5, min_abs_deviation=5.0)
    for value in (10, 11, 9, 10, 12, 9, 11, 10):
        detector.observe(value)
    verdict = detector.observe(60.0)
    assert verdict.is_anomaly is True
    assert verdict.z > 3.0
    assert verdict.deviation == pytest.approx(50.0)


def test_ordinary_variation_is_not_an_anomaly():
    detector = AnomalyDetector(sigma_threshold=3.0, min_samples=5, min_abs_deviation=5.0)
    for value in (10, 11, 9, 10, 12, 9, 11, 10):
        detector.observe(value)
    verdict = detector.observe(11.5)
    assert verdict.is_anomaly is False


def test_the_direction_is_reported():
    detector = AnomalyDetector(sigma_threshold=3.0, min_samples=5, min_abs_deviation=5.0)
    for value in (10, 11, 9, 10, 12, 9, 11, 10):
        detector.observe(value)
    assert detector.observe(60.0).direction == Direction.UP
    assert detector.observe(1.0).direction == Direction.DOWN


# --------------------------------------------------------------------------
# Level shift
# --------------------------------------------------------------------------

def test_a_level_shift_is_detected():
    """A baseline that has moved is not an anomaly — it is a new baseline.

    This is what distinguishes "the service got slower" from "the service
    had a spike", and a z-score alone cannot make that distinction.
    """
    detector = AnomalyDetector(sigma_threshold=3.0, min_samples=5, min_abs_deviation=5.0)
    for value in (10, 11, 9, 10, 12, 9, 11, 10):
        detector.observe(value)

    shifted = [50, 51, 49, 50, 52, 49, 51, 50]
    for value in shifted:
        detector.observe(value)

    assert detector.detect_level_shift(shifted + [10, 11, 9, 10])


def test_detect_level_shift_is_false_for_stable_data():
    detector = AnomalyDetector(sigma_threshold=3.0, min_samples=5)
    stable = [10, 11, 9, 10, 12, 9, 11, 10, 10, 11]
    assert detector.detect_level_shift(stable) is False


# --------------------------------------------------------------------------
# Scoring without observing
# --------------------------------------------------------------------------

def test_score_does_not_fold_the_value_into_the_baseline():
    detector = AnomalyDetector(sigma_threshold=3.0, min_samples=5, min_abs_deviation=5.0)
    for value in (10, 11, 9, 10, 12, 9, 11, 10):
        detector.observe(value)
    before = len(detector.robust)
    detector.score(999.0)
    assert len(detector.robust) == before


def test_reset_clears_the_baseline():
    detector = AnomalyDetector(min_samples=5)
    _warm(detector, 10.0, 10)
    detector.reset()
    assert len(detector.robust) == 0
    assert detector.ewma_baseline.count == 0
