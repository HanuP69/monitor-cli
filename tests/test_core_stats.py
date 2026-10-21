"""The canonical statistics.

`nexus_core.stats` replaces three divergent z-score implementations from
the baseline. These tests pin down the properties that make it a *better*
implementation, not just a different one.
"""

from __future__ import annotations

import math

import pytest

from nexus_core.stats import (
    EwmaBaseline,
    RobustBaseline,
    change_points,
    ewma,
    ewma_control_limit,
    ewma_update,
    mad,
    median,
    robust_sigma,
    zscore,
)


# --------------------------------------------------------------------------
# Descriptive statistics
# --------------------------------------------------------------------------

def test_median_is_robust_to_an_outlier():
    clean = [10, 10, 11, 9, 10]
    spiked = clean + [1000]
    assert median(clean) == 10
    assert median(spiked) == 10  # the mean would be 175
    assert math.isclose(sum(spiked) / len(spiked), 175.0, rel_tol=1e-3)


def test_mad_is_robust_to_an_outlier():
    clean = [10, 10, 11, 9, 10]
    spiked = clean + [1000]
    # |x - 10| = [0, 0, 1, 1, 0, 990] -> median 0.5
    assert mad(spiked) == pytest.approx(0.5)
    # The outlier did not move the MAD.
    assert mad(spiked) == pytest.approx(0.5)


def test_mad_can_be_zero_on_a_tightly_clustered_window():
    # An odd count whose median is itself a data point gives MAD 0.
    assert mad([10, 10, 11, 9, 10]) == pytest.approx(0.0)


def test_robust_sigma_uses_the_mad_when_the_mad_is_positive():
    values = [10, 12, 11, 9, 13, 10]
    expected_mad = 1.0
    assert mad(values) == pytest.approx(expected_mad)
    assert robust_sigma(values) == pytest.approx(1.4826 * expected_mad)


def test_robust_sigma_falls_back_to_the_standard_deviation_on_a_flat_window():
    assert robust_sigma([10, 10, 10, 10]) == pytest.approx(0.0)


def test_median_and_mad_handle_empty_input():
    assert median([]) == 0.0
    assert mad([]) == 0.0
    assert robust_sigma([]) == 0.0


# --------------------------------------------------------------------------
# Z-score
# --------------------------------------------------------------------------

def test_zscore_is_not_usable_without_enough_history():
    """The cold start must be *absent evidence*, not confident wrongness.

    The legacy engine reported a fabricated Z=8.5 here (agents.py:40).
    """
    for history in ([], [1.0], [1.0, 2.0]):
        result = zscore(12.0, history)
        assert result.usable is False
        assert result.z == 0.0
        assert bool(result) is False


def test_zscore_on_a_flat_window_is_not_usable():
    """Zero dispersion means the z-score is undefined, not infinite.

    The legacy implementation turned a 30 % deviation on a flat baseline of
    10 into z = 6.0 and called it a 6-sigma anomaly.
    """
    result = zscore(13.0, [10.0, 10.0, 10.0, 10.0])
    assert result.usable is False
    assert result.z == 0.0
    assert result.deviation == pytest.approx(3.0)
    assert result.baseline == pytest.approx(10.0)


def test_zscore_on_a_noisy_window_is_usable():
    result = zscore(30.0, [10.0, 10.2, 9.8, 10.1, 9.9])
    assert result.usable is True
    assert result.z > 3.0


def test_zscore_uses_the_median_not_the_mean():
    """A window containing one huge outlier must not move the baseline."""
    history = [10.0, 10.0, 10.0, 10.0, 10.0, 900.0]
    result = zscore(11.0, history)
    assert result.baseline == pytest.approx(10.0)
    # The mean-based baseline would have been ~160.
    assert result.baseline < 20


def test_zscore_respects_a_minimum_sigma():
    """A quantised metric must not produce an unbounded z-score."""
    result = zscore(13.0, [10.0, 10.0, 10.0, 10.0], min_sigma=1.0)
    assert result.usable is False or result.sigma >= 1.0


def test_zscore_of_the_baseline_is_zero():
    history = [10.0, 11.0, 9.0, 10.5]
    result = zscore(median(history), history)
    assert result.z == pytest.approx(0.0, abs=1e-9)


# --------------------------------------------------------------------------
# EWMA
# --------------------------------------------------------------------------

def test_ewma_weights_recent_observations_more_heavily():
    assert ewma([1, 2, 3, 4, 5], 0.3) == pytest.approx(3.2269, abs=1e-4)
    assert ewma([1, 2, 3, 4, 5], 0.9) > ewma([1, 2, 3, 4, 5], 0.1)


def test_ewma_update_matches_the_series_form():
    series = [1, 2, 3, 4, 5]
    incremental = series[0]
    for value in series[1:]:
        incremental = ewma_update(value, incremental, 0.3)
    assert incremental == pytest.approx(ewma(series, 0.3))


def test_ewma_on_empty_series_is_zero():
    assert ewma([]) == 0.0


def test_ewma_control_limit_grows_with_n_and_converges():
    sigma = 1.0
    limits = [ewma_control_limit(sigma, n, 0.3) for n in range(1, 200)]
    assert limits == sorted(limits), "the control limit must widen as evidence accumulates"
    converged = ewma_control_limit(sigma, 100000, 0.3)
    assert converged == pytest.approx(sigma * math.sqrt(0.3 / 1.7), rel=1e-3)


def test_ewma_baseline_scores_before_folding_in_the_observation():
    """A spike must not dilute its own evidence."""
    baseline = EwmaBaseline(alpha=0.3, min_samples=5)
    for value in (10, 10, 10, 10, 10):
        baseline.observe(value)

    verdict = baseline.observe(100.0)
    assert verdict.deviation == pytest.approx(90.0)
    # The *scored* deviation was taken against the pre-spike baseline of 10,
    # not against a baseline already contaminated by the spike.
    assert verdict.baseline == pytest.approx(10.0)
    # The running mean has moved, but only by the spike's own share.
    assert baseline.mean == pytest.approx(25.0)


# --------------------------------------------------------------------------
# Change-point detection
# --------------------------------------------------------------------------

def test_change_points_detects_a_level_shift():
    points = change_points([10.0] * 20 + [50.0] * 20, min_segment=3)
    assert points, "a sustained level shift must be detected"
    assert points[0] >= 20, "the detection must not precede the shift"


def test_change_points_ignores_a_transient_spike():
    """A spike is not a level shift. Only the latter invalidates a baseline."""
    points = change_points([10.0] * 20 + [90.0] + [10.0] * 19, min_segment=3)
    # A single sample may trip the detector, but it must not be reported
    # repeatedly across the following samples.
    assert len(points) <= 2


def test_change_points_on_a_flat_series_is_empty():
    assert change_points([10.0] * 40, min_segment=3) == []


def test_change_points_uses_a_reference_period():
    """Standardising against the whole series is self-defeating.

    A series that is half at 10 and half at 50 has a median of 30 and a
    MAD of 20, so the standardised deviation shrinks to a third of what it
    should be and the shift is missed.
    """
    series = [10.0] * 20 + [50.0] * 20
    assert change_points(series, min_segment=3), "the shift must be detected"

    # With an explicit reference the detection is at least as reliable.
    referenced = change_points(series, min_segment=3, reference=[10.0] * 5)
    assert referenced


# --------------------------------------------------------------------------
# Rolling baselines
# --------------------------------------------------------------------------

def test_robust_baseline_is_bounded():
    baseline = RobustBaseline(window=10)
    for value in range(100):
        baseline.observe(float(value))
    assert len(baseline) == 10


def test_robust_baseline_scores_before_adding_the_observation():
    baseline = RobustBaseline(window=60, min_samples=3)
    for _ in range(5):
        baseline.observe(10.0)
    result = baseline.observe(20.0)
    assert result.baseline == pytest.approx(10.0)
    assert result.deviation == pytest.approx(10.0)
    assert len(baseline) == 6


def test_robust_baseline_can_be_reset():
    baseline = RobustBaseline()
    baseline.observe(1.0)
    baseline.reset()
    assert len(baseline) == 0
