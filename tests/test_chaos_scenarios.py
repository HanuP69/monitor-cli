"""The chaos scenarios, as an opt-in test.

These stop containers and kill workers, so they cannot share the running
stack with the rest of the suite. They are therefore opt-in:

    NEXUS_CHAOS_TESTS=1 python -m pytest tests/test_chaos_scenarios.py -v

The same scenarios are available to an operator at any time:

    nexus chaos list
    nexus chaos test --scenario worker-crash-after-read
    nexus chaos test --suite reliability

**They are demonstrations, not assertions.** Each scenario injects a
failure and then measures what the system did about it. A test that
asserts "the system recovers" is worth much less than a scenario that
kills a process and then shows the incident was still investigated exactly
once.
"""

from __future__ import annotations

import os

import pytest

def _stack_available() -> tuple[bool, str]:
    try:
        import httpx

        response = httpx.get("http://127.0.0.1:8000/api/health", timeout=5)
        if response.status_code != 200:
            return False, f"the API returned {response.status_code}"
        return True, ""
    except Exception as exc:
        return False, f"the NEXUS API is not reachable ({exc}) — run 'nexus up'"


AVAILABLE, REASON = _stack_available()

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("NEXUS_CHAOS_TESTS") != "1",
        reason="the chaos scenarios stop containers; set NEXUS_CHAOS_TESTS=1 to run them",
    ),
    pytest.mark.skipif(not AVAILABLE, reason=REASON),
]


@pytest.mark.parametrize(
    "scenario",
    [
        "worker-crash-after-read",
        "worker-crash-after-persist",
        "duplicate-event-delivery",
        "stale-worker-overwrite",
        "redis-outage-during-investigation",
        "postgres-outage-during-write",
    ],
)
def test_the_scenario_passes(scenario):
    from nexus import chaos

    report = chaos.run(scenario)

    failed = [c for c in report.get("checks", []) if not c["passed"]]
    assert not failed, f"{scenario} failed: {failed}"
    assert report["passed"] is True, report
