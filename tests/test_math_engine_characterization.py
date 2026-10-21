"""Characterisation tests for the baseline diagnosis engine.

These lock in the *observable behaviour* of `agent-engine/math_engine.py` at
the frozen baseline commit `2f4e871`, so that the Phase 4 rewrite into
`nexus_core` can be proven behaviour-preserving where behaviour is worth
preserving — and so that every intentional behaviour change shows up as a
deliberate diff rather than a silent regression.

Defects that must NOT be preserved live in `test_known_defects.py`.
"""

from __future__ import annotations

import math

import pytest

from math_engine import (
    calculate_ewma,
    calculate_zscore,
    classify_metric_primitive,
    evaluate_decision_policy,
    get_downstream_descendants,
    infer_root_cause_topological,
)

TOPOLOGY = {
    "gateway": ["order-service"],
    "order-service": ["payment-service", "inventory-service"],
    "payment-service": ["redis"],
    "inventory-service": ["mongodb"],
    "redis": [],
    "mongodb": [],
}


# --------------------------------------------------------------------------
# calculate_zscore
# --------------------------------------------------------------------------

def test_zscore_with_no_history_is_inconclusive():
    """A cold start must not be reported as an anomaly."""
    z, mean, floor, is_anomaly = calculate_zscore([], 12.0)
    assert (z, mean, is_anomaly) == (0.0, 12.0, False)
    assert floor == pytest.approx(0.6)  # max(|12| * 0.05, 0.5)


def test_zscore_needs_three_samples():
    """With fewer than three samples the engine must abstain, not guess."""
    for history in ([], [1.0], [1.0, 2.0]):
        z, _mean, _floor, is_anomaly = calculate_zscore(history, 12.0)
        assert z == 0.0
        assert is_anomaly is False


def test_zscore_flat_baseline_uses_variance_floor():
    """A perfectly flat history falls back to the 5 % variance floor."""
    z, mean, floor, is_anomaly = calculate_zscore([10.0] * 4, 13.0)
    assert mean == pytest.approx(10.0)
    assert floor == pytest.approx(0.5)  # max(0.0, 0.05 * 10)
    assert z == pytest.approx(6.0)
    assert is_anomaly is True


def test_zscore_detects_a_real_spike():
    z, _mean, _floor, is_anomaly = calculate_zscore([10.0, 10.2, 9.8, 10.1, 9.9], 30.0)
    assert z > 3.0
    assert is_anomaly is True


# --------------------------------------------------------------------------
# calculate_ewma
# --------------------------------------------------------------------------

def test_ewma_is_recursive_and_weighted_to_the_recent_sample():
    assert calculate_ewma([1, 2, 3, 4, 5], 0.3) == pytest.approx(3.2269, abs=1e-4)


def test_ewma_on_empty_series_is_zero():
    assert calculate_ewma([]) == 0.0


# --------------------------------------------------------------------------
# classify_metric_primitive
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "metric,expected",
    [
        ("latency_ms", "LATENCY"),
        ("request_rate", "TRAFFIC"),
        ("memory_mb", "SATURATION"),
        ("cpu_percent", "SATURATION"),
        ("weird_thing", "UNKNOWN"),
    ],
)
def test_metric_primitive_classification(metric, expected):
    assert classify_metric_primitive(metric) == expected


# --------------------------------------------------------------------------
# get_downstream_descendants
# --------------------------------------------------------------------------

def test_descendants_are_transitive():
    assert get_downstream_descendants("order-service", TOPOLOGY) == [
        "payment-service",
        "inventory-service",
        "redis",
        "mongodb",
    ]


def test_descendants_of_a_leaf_is_empty():
    assert get_downstream_descendants("redis", TOPOLOGY) == []


def test_descendants_of_an_unknown_node_is_empty():
    assert get_downstream_descendants("does-not-exist", TOPOLOGY) == []


# --------------------------------------------------------------------------
# infer_root_cause_topological
# --------------------------------------------------------------------------

REDIS_POOL_ANOMALIES = [
    {"service": "redis", "metric": "redis_latency_ms", "value": 1620, "zScore": 18.2},
    {"service": "payment-service", "metric": "payment_latency_ms", "value": 2850, "zScore": 12.4},
]
REDIS_POOL_LOGS = ["[ERROR] Connection pool exhausted: 100/100 connections in use"]


def test_infer_root_cause_picks_the_saturated_dependency():
    root_cause, confidence, candidates = infer_root_cause_topological(
        service="payment-service",
        anomalies=REDIS_POOL_ANOMALIES,
        logs=REDIS_POOL_LOGS,
        historical_matches=[],
        topology=TOPOLOGY,
        nodes=list(TOPOLOGY.keys()),
    )
    assert root_cause == "redis"
    assert confidence == pytest.approx(0.9981, abs=1e-4)
    assert set(candidates) == set(TOPOLOGY.keys())
    assert sum(candidates.values()) == pytest.approx(1.0, abs=1e-3)


def test_infer_root_cause_candidate_set_is_closed():
    """Every candidate must be a node in the supplied topology."""
    _rc, _conf, candidates = infer_root_cause_topological(
        service="payment-service",
        anomalies=REDIS_POOL_ANOMALIES,
        logs=REDIS_POOL_LOGS,
        historical_matches=[],
        topology=TOPOLOGY,
        nodes=list(TOPOLOGY.keys()),
    )
    assert set(candidates).issubset(set(TOPOLOGY))


def test_infer_root_cause_is_deterministic():
    """Same input, same output. A hard requirement for a reproducible demo."""
    runs = [
        infer_root_cause_topological(
            service="payment-service",
            anomalies=REDIS_POOL_ANOMALIES,
            logs=REDIS_POOL_LOGS,
            historical_matches=[],
            topology=TOPOLOGY,
            nodes=list(TOPOLOGY.keys()),
        )
        for _ in range(5)
    ]
    assert len({r[0] for r in runs}) == 1
    assert len({r[1] for r in runs}) == 1


def test_infer_root_cause_handles_an_empty_topology():
    root_cause, confidence, candidates = infer_root_cause_topological(
        service="orphan-service",
        anomalies=[],
        logs=[],
        historical_matches=[],
        topology=None,
        nodes=None,
    )
    assert root_cause == "orphan-service"
    assert 0.0 <= confidence <= 1.0
    assert sum(candidates.values()) == pytest.approx(1.0, abs=1e-3)


# --------------------------------------------------------------------------
# evaluate_decision_policy
# --------------------------------------------------------------------------

def test_policy_marks_high_confidence_as_automatic():
    action, mode = evaluate_decision_policy("payment-service", 0.81, {"type": "service"})
    assert mode == "AUTOMATIC"
    assert "payment-service" in action


def test_policy_requires_approval_below_threshold():
    _action, mode = evaluate_decision_policy("payment-service", 0.79, {"type": "service"})
    assert mode == "MANUAL APPROVAL REQUIRED"


def test_policy_threshold_is_exactly_inclusive_at_080():
    """0.80 itself is AUTOMATIC — the boundary must not drift silently."""
    _action, mode = evaluate_decision_policy("x", 0.80, {"type": "service"})
    assert mode == "AUTOMATIC"


def test_policy_uses_container_metadata_when_available():
    action, mode = evaluate_decision_policy(
        "redis", 0.95, {"type": "cache", "container": "nexus-redis"}
    )
    assert action == "docker restart nexus-redis"
    assert mode == "AUTOMATIC"


def test_policy_handles_missing_metadata():
    action, mode = evaluate_decision_policy("redis", 0.5, None)
    assert action
    assert mode == "MANUAL APPROVAL REQUIRED"


def test_every_policy_action_is_a_non_empty_string():
    for confidence in (0.0, 0.5, 0.8, 1.0):
        action, mode = evaluate_decision_policy("svc", confidence, {"type": "service"})
        assert isinstance(action, str) and action.strip()
        assert mode in {"AUTOMATIC", "MANUAL APPROVAL REQUIRED"}
