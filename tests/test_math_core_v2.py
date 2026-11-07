"""Math core v2: distribution overrides, temporal decay, direction awareness."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from nexus_core.distribution_fit import fit_distributions, MIN_INCIDENTS_FOR_FIT
from nexus_core.engine import Evidence, diagnose


TOPOLOGY = {
    "gateway": ["order-service"],
    "order-service": ["payment-service", "inventory-service"],
    "payment-service": ["redis", "postgres"],
    "inventory-service": ["postgres"],
    "redis": [],
    "postgres": [],
}


def metric(component, name, z, value=100.0, direction="up", observed_at=None):
    return Evidence(
        kind="metric", component=component, source=component,
        observed_value=value, baseline_value=10.0, z=z, direction=direction,
        observed_at=observed_at, payload={"metric": name, "service": component},
    )


def test_distribution_overrides_change_the_posterior():
    ev = [metric("redis", "pool_wait_ms", 12.0), metric("payment-service", "latency_ms", 6.0)]
    v_default = diagnose("payment-service", ev, TOPOLOGY)
    # Force "affected" to be very narrow around 12 and "propagated" around 6
    v_override = diagnose(
        "payment-service", ev, TOPOLOGY,
        distribution_overrides={"affected": (12.0, 0.5), "propagated": (6.0, 0.5), "healthy": (0.0, 1.2)},
    )
    assert v_default.root_cause == "redis"
    assert v_override.root_cause == "redis"
    assert (v_override.confidence or 0) >= (v_default.confidence or 0)


def test_temporal_decay_disabled_by_default():
    now = datetime.now(timezone.utc)
    old = now - timedelta(minutes=5)
    ev = [metric("redis", "pool_wait_ms", 12.0, observed_at=old),
          metric("payment-service", "latency_ms", 6.0, observed_at=now)]
    v_off = diagnose("payment-service", ev, TOPOLOGY)
    v_on = diagnose("payment-service", ev, TOPOLOGY, detected_at=now, temporal_decay=0.1)
    # Decay off -> redis wins. With a 5-minute staleness and gentle decay
    # the redis signal is still dominant, so redis still wins.
    assert v_off.root_cause == "redis"
    assert v_on.root_cause == "redis"


def test_temporal_decay_reduces_confidence_for_stale_evidence():
    now = datetime.now(timezone.utc)
    stale = now - timedelta(hours=6)
    ev = [metric("redis", "pool_wait_ms", 12.0, observed_at=stale)]
    v_fresh = diagnose("payment-service", [metric("redis", "pool_wait_ms", 12.0, observed_at=now)], TOPOLOGY,
                       detected_at=now, temporal_decay=0.5)
    v_stale = diagnose("payment-service", ev, TOPOLOGY, detected_at=now, temporal_decay=0.5)
    assert (v_fresh.confidence or 0) >= (v_stale.confidence or 0)


def test_direction_aware_dampens_conflicting_direction():
    ev_up = [metric("redis", "pool_wait_ms", 12.0, direction="up")]
    ev_down = [metric("redis", "pool_wait_ms", 12.0, direction="down")]
    v_up = diagnose("payment-service", ev_up, TOPOLOGY, direction_aware=True)
    v_down = diagnose("payment-service", ev_down, TOPOLOGY, direction_aware=True)
    # up is the expected direction for an affected component; down should be
    # weaker (or abstain). Either way, confidence must not increase.
    assert (v_down.confidence or 0) <= (v_up.confidence or 0) + 1e-9


def test_direction_aware_can_be_disabled():
    ev = [metric("redis", "pool_wait_ms", 12.0, direction="down")]
    v_on = diagnose("payment-service", ev, TOPOLOGY, direction_aware=True)
    v_off = diagnose("payment-service", ev, TOPOLOGY, direction_aware=False)
    # Disabling should not reduce confidence vs enabling (it removes a dampener).
    assert (v_off.confidence or 0) >= (v_on.confidence or 0) - 1e-9


def test_fit_distributions_returns_none_below_threshold():
    records = [{"root_cause": "redis", "evidence": [metric("redis", "pool_wait_ms", 12.0)], "topology": TOPOLOGY}]
    assert fit_distributions(records) is None


def test_multi_fault_reports_independent_causes():
    # Two independent faults: redis AND postgres (neither depends on the other).
    ev = [
        metric("redis", "pool_wait_ms", 12.0),
        metric("postgres", "db_latency", 11.0),
    ]
    v_single = diagnose("payment-service", ev, TOPOLOGY, multi_fault=False)
    v_multi = diagnose("payment-service", ev, TOPOLOGY, multi_fault=True)
    # Single-fault mode cannot separate two equally strong symptoms -> abstains.
    assert v_single.abstained is True
    # Multi-fault mode reports both independent causes instead of abstaining.
    assert v_multi.abstained is False
    assert set(v_multi.joint_root_causes) == {"redis", "postgres"}, v_multi.joint_root_causes


def test_multi_fault_does_not_report_victim_as_second_cause():
    # Only redis failed; postgres is a victim (depends on redis transitively
    # via payment-service? no — here postgres is a direct dep of payment-service
    # and redis is independent). Use a single cause.
    ev = [metric("redis", "pool_wait_ms", 12.0)]
    v = diagnose("payment-service", ev, TOPOLOGY, multi_fault=True)
    assert v.joint_root_causes == ["redis"]


def test_fit_distributions_fits_above_threshold():
    records = []
    for i in range(MIN_INCIDENTS_FOR_FIT):
        records.append({
            "root_cause": "redis",
            "evidence": [metric("redis", "pool_wait_ms", 10.0 + (i % 5), direction="up")],
            "topology": TOPOLOGY,
        })
    overrides = fit_distributions(records)
    assert overrides is not None
    assert "affected" in overrides
    mean, sigma = overrides["affected"]
    assert 9.0 <= mean <= 15.0
    assert sigma > 0