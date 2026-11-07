"""M5: log evidence carries its own likelihood (severity-aware)."""

from __future__ import annotations

from nexus_core.engine import Evidence, diagnose


def test_fatal_log_is_stronger_than_warn():
    topo = {"a": ["b"], "b": []}
    # Same metric evidence in both; only the log severity differs.
    base_metric = Evidence(
        kind="metric", component="b", source="b",
        observed_value=10.0, baseline_value=1.0, z=5.0,
        payload={"metric": "latency_ms", "service": "b"},
    )
    fatal = Evidence(
        kind="log", component="b", source="b", detail="[FATAL] OOM killed",
        payload={"message": "[FATAL] OOM killed", "service": "b"},
    )
    warn = Evidence(
        kind="log", component="b", source="b", detail="[WARN] elevated latency",
        payload={"message": "[WARN] elevated latency", "service": "b"},
    )

    v_fatal = diagnose("a", [base_metric, fatal], topo)
    v_warn = diagnose("a", [base_metric, warn], topo)

    # Both should pick b; the fatal case should be at least as confident.
    assert v_fatal.root_cause == "b"
    assert v_warn.root_cause == "b"
    assert (v_fatal.confidence or 0) >= (v_warn.confidence or 0)


def test_log_magnitude_falls_back_to_default_for_unknown_severity():
    from nexus_core.engine import _log_magnitude, _magnitude, Evidence

    item = Evidence(kind="log", component="x", source="x", detail="something happened",
                    payload={"message": "something happened"})
    assert _log_magnitude(item) == 5.0
    assert _magnitude([item]) == 5.0