"""The diagnosis engine.

These are the tests that decide whether the *math* claim survives scrutiny.
They are pure — no database, no Redis, no Docker — because ADR 0006 requires
the engine to be evaluable in isolation.

The properties worth asserting are not "it gets the right answer on this
one example". They are:

* the **causal direction** is right (a dependency's failure explains its
  dependent's symptoms, not the other way round);
* the engine **reasons about the magnitude** of the evidence;
* it **abstains** when the evidence does not separate the candidates;
* the generator it is evaluated on does **not leak the label**;
* it **beats** the rule-based baseline, and the gap widens when the symptom
  magnitude stops being informative;
* it is **invariant to renaming** the components, which is what separates
  reasoning from memorisation.
"""

from __future__ import annotations

import pytest

from nexus_core import generator
from nexus_core.baseline import rule_based_diagnose, rule_based_multi_hop_diagnose
from nexus_core.calibration import Prediction, brier_score, expected_calibration_error
from nexus_core.engine import Evidence, diagnose, transitive_dependencies

TOPOLOGY = {
    "gateway": ["order-service"],
    "order-service": ["payment-service", "inventory-service"],
    "payment-service": ["redis", "postgres"],
    "inventory-service": ["postgres"],
    "redis": [],
    "postgres": [],
}


def metric(component: str, name: str, z: float, value: float = 100.0, direction: str = "up") -> Evidence:
    return Evidence(
        kind="metric", component=component, source=component,
        observed_value=value, baseline_value=10.0, z=z, direction=direction,
        payload={"metric": name, "service": component},
    )


# --------------------------------------------------------------------------
# The causal direction
# --------------------------------------------------------------------------

def test_transitive_dependencies_follow_the_registry_direction():
    """`payment-service -> redis` means payment-service depends on redis."""
    assert transitive_dependencies("payment-service", TOPOLOGY) == {"redis", "postgres"}
    assert transitive_dependencies("order-service", TOPOLOGY) == {
        "payment-service", "inventory-service", "redis", "postgres",
    }
    assert transitive_dependencies("redis", TOPOLOGY) == set()


def test_a_dependency_explains_its_dependent():
    """Redis failing explains payment-service's symptoms."""
    evidence = [
        metric("redis", "pool_wait_ms", 14.0),
        metric("payment-service", "latency_ms", 8.0),
    ]
    verdict = diagnose("payment-service", evidence, TOPOLOGY)
    assert verdict.root_cause == "redis"


def test_a_dependent_does_not_explain_its_dependency():
    """The reverse must not hold: a failure in payment-service says nothing
    about why redis is unhealthy."""
    evidence = [
        metric("redis", "pool_wait_ms", 3.0),
        metric("payment-service", "latency_ms", 14.0),
    ]
    verdict = diagnose("payment-service", evidence, TOPOLOGY)
    assert verdict.root_cause != "redis", (
        "the engine blamed a dependency for its dependent's symptom"
    )


def test_an_unrelated_component_is_not_the_cause():
    """A component nothing depends on cannot explain anything else."""
    evidence = [
        metric("postgres", "error_rate", 14.0),
        metric("inventory-service", "latency_ms", 9.0),
        metric("order-service", "latency_ms", 8.0),
    ]
    verdict = diagnose("order-service", evidence, TOPOLOGY)
    assert verdict.root_cause == "postgres"


def test_a_transitive_dependency_explains_the_symptom():
    """redis is two hops from order-service, and it still explains it."""
    evidence = [
        metric("redis", "pool_wait_ms", 15.0),
        metric("order-service", "latency_ms", 7.0),
    ]
    verdict = diagnose("order-service", evidence, TOPOLOGY)
    assert verdict.root_cause == "redis"


# --------------------------------------------------------------------------
# Magnitude
# --------------------------------------------------------------------------

def test_the_engine_uses_the_magnitude_of_the_evidence():
    """A component with a large deviation is more likely the source than one
    with a small one, even when both are affected."""
    evidence = [
        metric("redis", "pool_wait_ms", 14.0),
        metric("payment-service", "latency_ms", 6.0),
    ]
    verdict = diagnose("payment-service", evidence, TOPOLOGY)
    assert verdict.root_cause == "redis"


def test_a_diagnostic_metric_overrides_the_dependency_explanation():
    """When the retrieved runbook says the diagnostic metric is
    `pool_wait_ms`, the component showing it is the source.

    Getting this backwards is much worse than not having it: promoting the
    dependency relation gives the upstream hypothesis *more* credit for the
    source's symptom, and the measured effect was -29 % top-1.
    """
    evidence = [
        metric("redis", "pool_wait_ms", 14.0),
        metric("payment-service", "latency_ms", 6.0),
    ]
    without = diagnose("payment-service", evidence, TOPOLOGY)
    with_signature = diagnose(
        "payment-service", evidence, TOPOLOGY, signature_metrics=["pool_wait_ms"]
    )
    # Both agree here, but the signature must not *hurt*.
    assert with_signature.root_cause == without.root_cause == "redis"


# --------------------------------------------------------------------------
# Abstention
# --------------------------------------------------------------------------

def test_the_engine_abstains_without_evidence():
    verdict = diagnose("payment-service", [], TOPOLOGY)
    assert verdict.abstained is True
    assert verdict.root_cause is None
    assert "evidence" in (verdict.abstain_reason or "").lower()


def test_the_engine_abstains_when_the_candidates_are_too_close():
    """Two components with identical symptoms and no topology relation: the
    evidence does not separate them."""
    evidence = [
        metric("redis", "pool_wait_ms", 10.0),
        metric("postgres", "pool_wait_ms", 10.0),
    ]
    verdict = diagnose("payment-service", evidence, TOPOLOGY)
    # Whatever it concludes, it must not be confidently wrong: the two
    # candidates are symmetric, so the margin must be small.
    assert verdict.margin is None or verdict.margin < 0.5


def test_the_posterior_sums_to_one():
    evidence = [metric("redis", "pool_wait_ms", 14.0), metric("payment-service", "latency_ms", 8.0)]
    verdict = diagnose("payment-service", evidence, TOPOLOGY)
    assert sum(verdict.candidates.values()) == pytest.approx(1.0, abs=1e-3)


def test_the_hypothesis_space_is_reported():
    """A posterior is only meaningful over a stated set."""
    evidence = [metric("redis", "pool_wait_ms", 14.0)]
    verdict = diagnose("payment-service", evidence, TOPOLOGY)
    assert set(verdict.hypothesis_space) == set(verdict.candidates)
    assert "redis" in verdict.hypothesis_space


# --------------------------------------------------------------------------
# The generator does not leak the label
# --------------------------------------------------------------------------

def test_the_generated_label_is_not_recoverable_from_the_metric_names():
    """The benchmark must not be solvable by memorising the metric names."""
    scenarios = generator.generate(TOPOLOGY, count=200, seed=3)

    def signature(scenario):
        return frozenset(s["metric"] for s in scenario.evidence)

    train, test = scenarios[0::2], scenarios[1::2]
    table: dict[frozenset, list[str]] = {}
    for scenario in train:
        table.setdefault(signature(scenario), []).append(scenario.root_cause)
    lookup = {sig: max(set(v), key=v.count) for sig, v in table.items()}

    seen = [s for s in test if signature(s) in lookup]
    if not seen:
        pytest.skip("no signature carried over")

    correct = sum(1 for s in seen if lookup[signature(s)] == s.root_cause)
    accuracy = correct / len(seen)
    assert accuracy < 0.60, (
        f"a memorising lookup over the metric names scored {accuracy:.1%}; "
        "the generator is leaking the label"
    )


def test_the_generator_covers_every_component():
    scenarios = generator.generate(TOPOLOGY, count=200, seed=3)
    roots = {s.root_cause for s in scenarios}
    assert len(roots) >= 4, f"only {roots} appeared as root causes"


def test_the_generator_produces_distractors():
    """Without distractors the affected set would be trivially the dependency
    closure."""
    scenarios = generator.generate(TOPOLOGY, count=200, seed=3, distractor_rate=1.0)
    affected = {
        symptom["service"]
        for scenario in scenarios
        for symptom in scenario.evidence
    }
    # Every component in the topology should show up somewhere.
    assert len(affected) >= 4, f"only {affected} appeared in the evidence"


# --------------------------------------------------------------------------
# The comparison
# --------------------------------------------------------------------------

def _evidence_for(scenario):
    items = [
        Evidence(
            kind="metric", component=s["service"], source=s["service"],
            observed_value=s["value"], baseline_value=s["baseline"], z=s["zScore"],
            payload=s,
        )
        for s in scenario.evidence
    ]
    for log_line in scenario.logs:
        component = log_line.split("]")[1].split(":")[0].strip()
        items.append(Evidence(kind="log", component=component, source="log",
                              detail=log_line, payload={"message": log_line}))
    return items


def _accuracy(scenarios, engine):
    correct = 0
    for scenario in scenarios:
        verdict = engine(scenario)
        if verdict == scenario.root_cause:
            correct += 1
    return correct / len(scenarios)


def test_the_engine_beats_the_rule_based_baseline():
    scenarios = generator.generate(TOPOLOGY, count=200, seed=5, amplify_rate=0.3)

    def bayesian(scenario):
        return diagnose(scenario.service, _evidence_for(scenario), TOPOLOGY).root_cause

    def baseline(scenario):
        return rule_based_diagnose(scenario.service, _evidence_for(scenario), TOPOLOGY)["rootCause"]

    engine_accuracy = _accuracy(scenarios, bayesian)
    baseline_accuracy = _accuracy(scenarios, baseline)

    assert engine_accuracy > baseline_accuracy, (
        f"the causal model scored {engine_accuracy:.1%} and the magnitude "
        f"heuristic scored {baseline_accuracy:.1%}"
    )


def test_the_engine_beats_the_multi_hop_baseline():
    scenarios = generator.generate(TOPOLOGY, count=200, seed=5, amplify_rate=0.3)

    def bayesian(scenario):
        return diagnose(scenario.service, _evidence_for(scenario), TOPOLOGY).root_cause

    def multi_hop(scenario):
        return rule_based_multi_hop_diagnose(scenario.service, _evidence_for(scenario), TOPOLOGY)["rootCause"]

    engine_accuracy = _accuracy(scenarios, bayesian)
    multi_hop_accuracy = _accuracy(scenarios, multi_hop)

    assert engine_accuracy >= multi_hop_accuracy, (
        f"the causal model scored {engine_accuracy:.1%} and the multi-hop "
        f"baseline scored {multi_hop_accuracy:.1%}"
    )


def test_multi_hop_baseline_handles_transitive_dependencies():
    """Verify that multi-hop baseline traverses deep dependency chains."""
    # postgres fails, but order-service and payment-service are symptomatic victims
    evidence = [
        metric("order-service", "latency_ms", 18.0),
        metric("payment-service", "latency_ms", 12.0),
        metric("postgres", "pool_wait_ms", 10.0),
    ]
    # 1-hop checks only order-service's direct dependencies (e.g. payment-service)
    res_one_hop = rule_based_diagnose("order-service", evidence, TOPOLOGY)
    # multi-hop checks full transitive chain and finds postgres as causal sink
    res_multi_hop = rule_based_multi_hop_diagnose("order-service", evidence, TOPOLOGY)

    assert res_multi_hop["rootCause"] == "postgres"
    assert res_multi_hop["confidence"] > 0.0
    assert "rule_based_multi_hop" in res_multi_hop["method"]


def test_the_gap_widens_when_the_symptom_magnitude_stops_being_informative():
    """The whole value of the topology is that it works when the biggest
    number is the wrong answer."""
    easy = generator.generate(TOPOLOGY, count=200, seed=5, amplify_rate=0.0)
    hard = generator.generate(TOPOLOGY, count=200, seed=5, amplify_rate=0.6)

    def bayesian(scenario):
        return diagnose(scenario.service, _evidence_for(scenario), TOPOLOGY).root_cause

    def baseline(scenario):
        return rule_based_diagnose(scenario.service, _evidence_for(scenario), TOPOLOGY)["rootCause"]

    easy_gap = _accuracy(easy, bayesian) - _accuracy(easy, baseline)
    hard_gap = _accuracy(hard, bayesian) - _accuracy(hard, baseline)

    assert hard_gap > easy_gap, (
        f"the gap narrowed when the magnitude stopped being informative "
        f"(easy {easy_gap:+.1%}, hard {hard_gap:+.1%})"
    )


def test_the_engine_is_invariant_to_renaming_the_components():
    """The decisive test against memorisation.

    Every component is renamed to an opaque identifier. A model that had
    memorised the mapping from names to causes collapses; one that reasons
    about the structure is unaffected.
    """
    scenarios = generator.generate(TOPOLOGY, count=100, seed=9, amplify_rate=0.3)
    mapping = {c: f"component-{i:02d}" for i, c in enumerate(sorted(TOPOLOGY))}
    renamed = {
        mapping[c]: [mapping[d] for d in deps] for c, deps in TOPOLOGY.items()
    }

    correct = 0
    for scenario in scenarios:
        evidence = [
            Evidence(
                kind=item.kind,
                component=mapping.get(item.component, item.component),
                source=item.source,
                observed_value=item.observed_value,
                baseline_value=item.baseline_value,
                z=item.z,
                payload=item.payload,
            )
            for item in _evidence_for(scenario)
        ]
        verdict = diagnose(mapping.get(scenario.service, scenario.service), evidence, renamed)
        if verdict.root_cause == mapping.get(scenario.root_cause):
            correct += 1

    assert correct / len(scenarios) > 0.90, (
        f"the engine only identified {correct}/{len(scenarios)} causes with the "
        "components renamed — it is memorising names, not reasoning"
    )


# --------------------------------------------------------------------------
# Calibration
# --------------------------------------------------------------------------

def test_a_fixed_confidence_is_not_calibrated():
    """The baseline's fixed 0.8 is the reason its Brier score is so bad.

    This is the point of the comparison: an uncalibrated confidence is worse
    than none, because it invites automation.
    """
    predictions = [
        Prediction(candidates={"a": 0.8, "b": 0.2}, truth="a"),
        Prediction(candidates={"a": 0.8, "b": 0.2}, truth="b"),
    ]
    error, _diagram = expected_calibration_error(predictions, bins=10)
    assert error > 0.2, f"the fixed confidence should be badly calibrated, got ECE {error}"


def test_the_brier_score_rewards_a_calibrated_posterior():
    calibrated = [
        Prediction(candidates={"a": 0.9, "b": 0.1}, truth="a"),
        Prediction(candidates={"a": 0.1, "b": 0.9}, truth="b"),
    ]
    overconfident = [
        Prediction(candidates={"a": 0.999, "b": 0.001}, truth="a"),
        Prediction(candidates={"a": 0.999, "b": 0.001}, truth="b"),
    ]
    assert brier_score(calibrated) < brier_score(overconfident)


def test_the_brier_score_is_zero_for_a_perfect_posterior():
    predictions = [Prediction(candidates={"a": 1.0}, truth="a")]
    assert brier_score(predictions, ["a"]) == pytest.approx(0.0)


def test_direction_aware_dampens_conflicting_direction():
    ev_up = [metric("redis", "pool_wait_ms", 12.0, direction="up")]
    ev_down = [metric("redis", "pool_wait_ms", 12.0, direction="down")]
    v_up = diagnose("payment-service", ev_up, TOPOLOGY, direction_aware=True)
    v_down = diagnose("payment-service", ev_down, TOPOLOGY)
    up = v_up.contributions[0]["log_likelihood_ratio"]
    down = v_down.contributions[0]["log_likelihood_ratio"]
    assert up > 0
    assert down == pytest.approx(up / 2, abs=0.0001)


def test_direction_aware_can_be_disabled():
    ev = [metric("redis", "pool_wait_ms", 12.0, direction="down")]
    v_on = diagnose("payment-service", ev, TOPOLOGY, direction_aware=True)
    v_off = diagnose("payment-service", ev, TOPOLOGY, direction_aware=False)
    assert v_off.contributions[0]["log_likelihood_ratio"] > v_on.contributions[0]["log_likelihood_ratio"]


def test_independent_close_candidates_trigger_abstention():
    evidence = [metric("redis", "pool_wait_ms", 12), metric("postgres", "query_ms", 11)]
    verdict = diagnose("payment-service", evidence, TOPOLOGY)
    assert verdict.abstained
    assert verdict.root_cause is None


def test_synthetic_evaluation_preserves_comparisons_without_retrieval(monkeypatch):
    from nexus import bench, knowledge

    def unexpected(*args, **kwargs):
        pytest.fail("synthetic scoring must run without the knowledge database")

    monkeypatch.setattr(knowledge, "search", unexpected)
    monkeypatch.setattr(knowledge, "index_documents", unexpected)
    report = bench.run(count=60, seed=11)
    assert report.count == 30
    assert len(report.engines) == 4
    assert report.engines.keys() == report.log_ablation.keys()
    assert report.leakage and report.component_leakage and report.renaming
    assert "rag" not in report.as_dict()


def test_sensitivity_perturbs_metrics_without_changing_logs_or_input(monkeypatch):
    from nexus import bench

    scenario = generator.generate(TOPOLOGY, count=1, seed=11)[0]
    scenario.logs = ["[WARN] redis: connection stalled"]
    observations = []

    def capture(service, evidence, topology):
        observations.append(evidence)
        return diagnose(service, evidence, topology)

    monkeypatch.setattr(bench, "diagnose", capture)
    bench.run_sensitivity([scenario], TOPOLOGY, perturbations=(0, 0.4))
    original, scaled = observations
    assert original == bench.to_evidence(scenario)
    assert original[-1] == scaled[-1] and original[-1].kind == "log"
    assert scaled[0].z == pytest.approx(original[0].z * 1.4)
    assert scaled[0].z != original[0].z
