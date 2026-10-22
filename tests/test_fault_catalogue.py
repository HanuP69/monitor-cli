"""The fault catalogue.

ADR 0009: every fault is a declarative document with its injection, its
revert, its ground truth and its machine-checkable assertions. This module
pins that shape so the catalogue cannot silently drift.
"""

from __future__ import annotations

import pathlib

import pytest

from nexus import faults

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
CATALOGUE_DIR = REPO_ROOT / "chaos" / "catalog"


def test_the_catalogue_loads():
    scenarios = faults.load_catalogue()
    assert scenarios, "the catalogue is empty"
    assert len(scenarios) >= 15, f"only {len(scenarios)} scenarios"


def test_every_scenario_has_a_revert():
    """A scenario that cannot be undone contaminates every scenario after it."""
    for scenario in faults.load_catalogue():
        assert scenario.revert, f"{scenario.id} has no revert procedure"


def test_every_scenario_has_machine_checkable_assertions():
    for scenario in faults.load_catalogue():
        assert scenario.assertions, f"{scenario.id} has no assertions"


def test_every_scenario_has_ground_truth():
    for scenario in faults.load_catalogue():
        assert scenario.ground_truth, f"{scenario.id} has no ground truth"
        assert scenario.expected_root_cause, f"{scenario.id} has no expected root cause"


def test_the_expected_cause_is_never_in_not_root_cause():
    """A scenario that says 'the cause is X' and also 'not X' is broken."""
    for scenario in faults.load_catalogue():
        assert scenario.expected_root_cause not in scenario.not_root_cause, scenario.id


def test_the_assertion_kinds_are_known():
    known = {
        "diagnosis.top1", "diagnosis.excludes", "incident.created",
        "attribution.trigger_matched", "reliability.no_lost_jobs",
    }
    for scenario in faults.load_catalogue():
        for assertion in scenario.assertions:
            for key in assertion:
                assert key in known, f"{scenario.id}: unknown assertion '{key}'"


def test_the_catalogue_covers_every_layer():
    scenarios = faults.load_catalogue()
    layers = {s.layer for s in scenarios}
    expected = {"edge", "application", "database", "cache", "queue",
                "infrastructure", "network", "compound"}
    assert expected <= layers, f"missing layers: {expected - layers}"


def test_the_catalogue_has_a_compound_scenario():
    scenarios = faults.load_catalogue()
    assert any(s.layer == "compound" for s in scenarios), (
        "no compound scenario — the engine is never tested against two "
        "independent failures at once"
    )


def test_the_request_triggered_scenario_carries_trigger_ground_truth():
    scenarios = {s.id: s for s in faults.load_catalogue()}
    scenario = scenarios.get("request-triggered-failure")
    assert scenario is not None
    assert scenario.ground_truth.get("trigger_request"), (
        "the request-triggered scenario has no trigger ground truth"
    )


def test_injecting_an_unknown_scenario_fails_cleanly():
    with pytest.raises(KeyError):
        faults.get_scenario("this-scenario-does-not-exist")


def test_the_catalogue_yaml_is_valid():
    import yaml

    path = CATALOGUE_DIR / "nexus.yaml"
    assert path.exists()
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(raw, list)
    assert all(isinstance(entry, dict) for entry in raw)


def test_the_catalogue_has_at_least_one_scenario_per_layer():
    from collections import Counter

    scenarios = faults.load_catalogue()
    by_layer = Counter(s.layer for s in scenarios)
    for layer in ("edge", "application", "database", "cache", "infrastructure"):
        assert by_layer[layer] >= 1, f"layer {layer} has no scenarios"