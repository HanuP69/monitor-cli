"""The move into `nexus_core` was behaviour-preserving.

`nexus_core/diagnosis.py` holds the topological inference that used to live
in `agent-engine/math_engine.py`. Moving it means the product image does
not have to ship the legacy directory, and it puts the engine where ADR
0006 says it belongs.

But a move that changes behaviour is not a move. This module runs **both**
implementations over the same inputs and requires identical output, so the
claim is checked rather than asserted.

Phase 5 replaces the algorithm in place. The diff against this file is
then the record of exactly what changed.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_ENGINE = REPO_ROOT / "agent-engine"

if str(AGENT_ENGINE) not in sys.path:
    sys.path.insert(0, str(AGENT_ENGINE))

from nexus_core.diagnosis import (  # noqa: E402
    classify_metric_primitive,
    get_downstream_descendants,
    infer_root_cause_topological,
)

legacy = pytest.importorskip(
    "math_engine",
    reason="the legacy engine is not present; this is expected once Phase 5 removes it",
)

TOPOLOGY = {
    "gateway": ["order-service"],
    "order-service": ["payment-service", "inventory-service"],
    "payment-service": ["redis"],
    "inventory-service": ["mongodb"],
    "redis": [],
    "mongodb": [],
}

CASES = [
    {
        "name": "redis pool exhaustion",
        "service": "payment-service",
        "anomalies": [
            {"service": "redis", "metric": "redis_latency_ms", "value": 1620, "zScore": 18.2},
            {"service": "payment-service", "metric": "payment_latency_ms", "value": 2850, "zScore": 12.4},
        ],
        "logs": ["[ERROR] Connection pool exhausted: 100/100 connections in use"],
    },
    {
        "name": "slow database",
        "service": "inventory-service",
        "anomalies": [
            {"service": "inventory-service", "metric": "db_latency_ms", "value": 3100, "zScore": 22.1},
            {"service": "inventory-service", "metric": "cpu_percent", "value": 94, "zScore": 8.9},
        ],
        "logs": ["[WARN] MongoDB execution plan: COLLSCAN detected"],
    },
    {
        "name": "traffic surge with no metric evidence",
        "service": "gateway",
        "anomalies": [
            {"service": "gateway", "metric": "request_rate", "value": 900, "zScore": 4.2},
        ],
        "logs": [],
    },
    {
        "name": "container died",
        "service": "payment-service",
        "anomalies": [
            {"service": "payment-service", "metric": "container_state", "value": "Exited (137)", "zScore": 0},
        ],
        "logs": ["[ERROR] OOM killed process"],
    },
    {
        "name": "empty evidence",
        "service": "gateway",
        "anomalies": [],
        "logs": [],
    },
]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_the_move_was_behaviour_preserving(case):
    """The two implementations must agree exactly."""
    new = infer_root_cause_topological(
        service=case["service"],
        anomalies=case["anomalies"],
        logs=case["logs"],
        historical_matches=[],
        topology=TOPOLOGY,
        nodes=list(TOPOLOGY.keys()),
    )
    old = legacy.infer_root_cause_topological(
        service=case["service"],
        anomalies=case["anomalies"],
        logs=case["logs"],
        historical_matches=[],
        topology=TOPOLOGY,
        nodes=list(TOPOLOGY.keys()),
    )

    assert new[0] == old[0], "the root cause changed"
    assert new[1] == pytest.approx(old[1], abs=1e-9), "the confidence changed"
    assert new[2] == old[2], "the candidate distribution changed"


@pytest.mark.parametrize(
    "metric",
    ["latency_ms", "request_rate", "error_rate", "memory_mb", "cpu_percent", "unknown_thing"],
)
def test_metric_classification_is_unchanged(metric):
    assert classify_metric_primitive(metric) == legacy.classify_metric_primitive(metric)


def test_descendants_are_unchanged():
    assert get_downstream_descendants("order-service", TOPOLOGY) == \
        legacy.get_downstream_descendants("order-service", TOPOLOGY)


# --------------------------------------------------------------------------
# The inherited defects, pinned so Phase 5's change is visible
# --------------------------------------------------------------------------

def test_the_error_rate_misclassification_is_still_present():
    """**Inherited defect.** `error_rate` is classified as TRAFFIC.

    The TRAFFIC keywords are tested before the ERROR keywords, and "rate"
    matches first. The single most diagnostic signal in an SRE system is
    therefore misfiled, which costs it the downstream-propagation
    treatment that ERRORS and SATURATION receive.

    Phase 5 fixes this. This test is inverted then.
    """
    assert classify_metric_primitive("error_rate") == "TRAFFIC"
    assert classify_metric_primitive("http_5xx_rate") == "TRAFFIC"


def test_the_output_is_a_softmax_not_a_posterior():
    """**Inherited defect.** The confidence is a normalised score.

    Two correlated symptoms about one fault produce a confidence of 0.99,
    which is not a probability. Phase 5 replaces this with an explicit
    posterior. This test is inverted then.
    """
    _cause, confidence, _candidates = infer_root_cause_topological(
        service="payment-service",
        anomalies=[
            {"service": "redis", "metric": "redis_latency_ms", "value": 1620, "zScore": 18.2},
            {"service": "payment-service", "metric": "payment_latency_ms", "value": 2850, "zScore": 12.4},
        ],
        logs=["[ERROR] Connection pool exhausted"],
        historical_matches=[],
        topology=TOPOLOGY,
        nodes=list(TOPOLOGY.keys()),
    )
    assert confidence > 0.99
