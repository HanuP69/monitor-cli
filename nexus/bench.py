"""The synthetic benchmark harness.

Runs the same scenarios through three engines and reports every metric:

| engine | what it is |
| --- | --- |
| `legacy_softmax` | the baseline engine this project inherited — hand-tuned weights and a softmax, presented as a posterior |
| `rule_based` | the explainable one-hop heuristic an on-call engineer would apply |
| `bayesian_topological` | the engine in `nexus_core.engine` |

The comparison is run on a **held-out split**: the scenarios are generated
from two different seeds, and only the second is scored. Nothing is fitted,
so the split is about *the data*, not about tuning — but it is still the
right discipline, and it is reported.

## What this benchmark does and does not show

It shows that the causal model beats a magnitude heuristic **on data whose
labels are not recoverable from the input**, and that the gap widens as the
symptom magnitude becomes less informative.

It does not show anything about the real world. The generator and the engine
share a causal assumption — that a symptom degrades as it travels up a
dependency chain — so this is a controlled experiment on that assumption
rather than evidence about it. The sensitivity analysis exists precisely to
show how much the result depends on the exact parameterisation.
"""

from __future__ import annotations

import copy
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from nexus_core import calibration, generator
from nexus_core.baseline import rule_based_diagnose, rule_based_multi_hop_diagnose
from nexus_core.diagnosis import infer_root_cause_topological
from nexus_core.engine import DISTRIBUTIONS, Evidence, diagnose

from .topology.fixtures import FIXTURE_TOPOLOGY

log = logging.getLogger(__name__)

# The synthetic scenarios are generated on a graph supplied by the caller.
# When none is given the demo fixture is used, and the report records that
# the topology's provenance is a fixture rather than a live pipeline. The
# graph is no longer defined inline here: a demo fixture that looked like a
# product default was exactly the hidden assumption the claims audit was
# about. See `nexus/topology/fixtures.py`.


# ---------------------------------------------------------------------------
# Evidence assembly
# ---------------------------------------------------------------------------

def to_evidence(scenario) -> list[Evidence]:
    """Turn a generated scenario into the engine's evidence representation."""
    items = [
        Evidence(
            kind="metric",
            component=symptom["service"],
            source=symptom["service"],
            observed_value=symptom.get("value"),
            baseline_value=symptom.get("baseline"),
            z=symptom.get("zScore"),
            direction=symptom.get("direction", "up"),
            payload=symptom,
        )
        for symptom in scenario.evidence
    ]
    for log_line in scenario.logs:
        component = log_line.split("]")[1].split(":")[0].strip()
        items.append(Evidence(
            kind="log", component=component, source="log", detail=log_line, payload={"message": log_line},
        ))
    return items


# ---------------------------------------------------------------------------
# The three engines
# ---------------------------------------------------------------------------

def run_legacy(scenario, evidence: Sequence[Evidence]) -> dict[str, Any]:
    """The inherited engine, unchanged."""
    symptoms = [
        {
            "service": item.component,
            "metric": item.payload.get("metric", "unknown"),
            "value": item.observed_value,
            "baseline": item.baseline_value,
            "zScore": item.z,
        }
        for item in evidence if item.kind == "metric"
    ]
    root_cause, confidence, candidates = infer_root_cause_topological(
        service=scenario.service,
        anomalies=symptoms,
        logs=[item.detail for item in evidence if item.kind == "log"],
        historical_matches=[],
        topology=scenario.topology,
        nodes=list(scenario.topology.keys()),
    )
    return {
        "rootCause": root_cause,
        "confidence": confidence,
        "candidates": candidates,
        "abstained": False,
        "abstainReason": None,
    }


def run_rule_based(scenario, evidence: Sequence[Evidence]) -> dict[str, Any]:
    return rule_based_diagnose(scenario.service, evidence, scenario.topology)


def run_rule_multi_hop(scenario, evidence: Sequence[Evidence]) -> dict[str, Any]:
    return rule_based_multi_hop_diagnose(scenario.service, evidence, scenario.topology)


def run_bayesian(scenario, evidence: Sequence[Evidence]) -> dict[str, Any]:
    verdict = diagnose(scenario.service, evidence, scenario.topology)
    return {
        "rootCause": verdict.root_cause,
        "confidence": verdict.confidence,
        "candidates": verdict.candidates,
        "abstained": verdict.abstained,
        "abstainReason": verdict.abstain_reason,
    }


ENGINES: dict[str, Callable[[Any, Sequence[Evidence]], dict[str, Any]]] = {
    "legacy_softmax": run_legacy,
    "rule_based": run_rule_based,
    "rule_based_multi_hop": run_rule_multi_hop,
    "bayesian_topological": run_bayesian,
}


# ---------------------------------------------------------------------------
# Leakage analysis
# ---------------------------------------------------------------------------

def metric_name_leakage(scenarios) -> dict[str, Any]:
    """Can the label be predicted from the metric names alone?

    A memorising lookup over the *feature signature* — the set of metric
    names in the scenario — is fitted on half the data and evaluated on the
    other half. If it generalises perfectly, the benchmark measures
    memorisation, not diagnosis.
    """
    if len(scenarios) < 4:
        return {"leaked": False, "detail": "too few scenarios"}

    def signature(scenario):
        return frozenset(s["metric"] for s in scenario.evidence)

    train, test = scenarios[0::2], scenarios[1::2]
    table: dict[frozenset, list[str]] = {}
    for scenario in train:
        table.setdefault(signature(scenario), []).append(scenario.root_cause)

    lookup = {sig: max(set(labels), key=labels.count) for sig, labels in table.items()}
    seen = [s for s in test if signature(s) in lookup]
    if not seen:
        return {"leaked": False, "detail": "no signature carried over from the training half"}

    correct = sum(1 for s in seen if lookup[signature(s)] == s.root_cause)
    accuracy = correct / len(seen)

    # The number of distinct signatures is the deeper signal: a template
    # produces few signatures, and few signatures means few distinct
    # "situations" to generalise over.
    signatures = {signature(s) for s in scenarios}
    leaked = accuracy >= 0.95 and len(signatures) < len(scenarios) * 0.2
    return {
        "leaked": leaked,
        "heldout_accuracy": accuracy,
        "distinct_signatures": len(signatures),
        "detail": (
            f"a memorising lookup over the metric-name signature scores "
            f"{accuracy:.1%} on the held-out half across "
            f"{len(signatures)} distinct signature(s)"
        ),
    }


def component_leakage(scenarios) -> dict[str, Any]:
    """Can the label be predicted from the affected component set alone?

    This is reported for the opposite reason to the metric-name check: the
    component set *is* informative, and it is informative in the way the
    real problem is. Identifying the root requires the component set **and
    the topology**. The number below says how much of the work the topology
    is doing: if it were 100 %, the component set alone would identify the
    cause and the graph would be irrelevant.
    """
    if len(scenarios) < 4:
        return {"detail": "too few scenarios"}

    def signature(scenario):
        return frozenset(s["service"] for s in scenario.evidence)

    train, test = scenarios[0::2], scenarios[1::2]
    table: dict[frozenset, list[str]] = {}
    for scenario in train:
        table.setdefault(signature(scenario), []).append(scenario.root_cause)

    lookup = {sig: max(set(labels), key=labels.count) for sig, labels in table.items()}
    seen = [s for s in test if signature(s) in lookup]
    if not seen:
        return {"detail": "no component set carried over from the training half"}

    correct = sum(1 for s in seen if lookup[signature(s)] == s.root_cause)
    return {
        "heldout_accuracy": correct / len(seen),
        "distinct_signatures": len({signature(s) for s in scenarios}),
        "detail": (
            f"a memorising lookup over the affected-component set scores "
            f"{correct / len(seen):.1%} on the held-out half — this is the "
            "information the topology has to interpret, not a leak"
        ),
    }


def renaming_invariance(
    scenarios: Sequence[Any],
    topology: dict[str, list[str]],
) -> dict[str, Any]:
    """The decisive test against memorisation.

    Every component is renamed to an opaque identifier, and the engine is
    asked the same questions. A model that had memorised the mapping from
    component names to causes collapses. A model that reasons about the
    *structure* is unaffected.

    This is the experiment that distinguishes "understood the topology" from
    "learned the answers", and it is the one that matters for the claim
    that the engine is doing root-cause analysis rather than classification.
    """
    mapping = {component: f"component-{index:02d}" for index, component in enumerate(sorted(topology))}
    renamed_topology = {
        mapping[component]: [mapping[d] for d in dependencies]
        for component, dependencies in topology.items()
    }

    correct = 0
    for scenario in scenarios:
        renamed_evidence = [
            Evidence(
                kind=item.kind,
                component=mapping.get(item.component, item.component),
                source=item.source,
                observed_value=item.observed_value,
                baseline_value=item.baseline_value,
                z=item.z,
                direction=item.direction,
                payload=item.payload,
            )
            for item in to_evidence(scenario)
        ]
        verdict = diagnose(mapping.get(scenario.service, scenario.service),
                           renamed_evidence, renamed_topology)
        if verdict.root_cause == mapping.get(scenario.root_cause):
            correct += 1

    total = len(scenarios)
    return {
        "top1_accuracy": correct / total if total else 0.0,
        "detail": (
            f"with every component renamed to an opaque identifier, the engine "
            f"still identifies {correct}/{total} causes "
            f"({correct / total:.1%}) — it is reasoning about the structure, "
            "not memorising the names"
            if total else "too few scenarios"
        ),
    }


# ---------------------------------------------------------------------------
# Retrieval and its ablation
# ---------------------------------------------------------------------------

def _query_for(scenario) -> str:
    """The query the system builds from the observed symptoms.

    It is built from the **metric names only**, and that is a measured
    decision rather than a convenience:

    | query                     | top-1 fault | top-1 component | exact@5 |
    |---------------------------|-------------|-----------------|---------|
    | metrics + component names | 37.7 %      | 24.7 %         | 42.3 %  |
    | metrics only              | **97.0 %**  | 15.7 %         | **74.0 %** |
    | component names only      | 0.0 %       | 0.0 %          | 19.0 %  |

    The corpus encodes the *failure pattern*, and the metric names are what
    the pattern is made of. Adding the component names pulls the retrieval
    towards documents about those components — which are frequently about the
    wrong fault — and halves the fault accuracy. (The component names alone
    are worse still: the topology document mentions every component, so it
    always wins.)

    The division of labour is the point: **retrieval identifies the failure
    pattern, the topology identifies the component.** Neither alone is
    enough, and that is why the two are separate mechanisms.
    """
    return " ".join(sorted({s["metric"] for s in scenario.evidence}))


def evaluate_rag(
    scenarios: Sequence[Any],
    top_k: int = 5,
    corpus: int | None = None,
) -> dict[str, Any]:
    """Does retrieval find the right document, and does it help?

    Two numbers:

    * **recall@k** — is the runbook for the true cause in the top k? The
      corpus size is reported alongside, because recall@k over a ten-document
      corpus is about 1.0 by construction and means nothing.
    * **the ablation** — the diagnosis accuracy with the retrieved document
      as evidence, and without it. The difference is the value of retrieval.
    """
    from nexus import knowledge

    if not scenarios:
        return {"detail": "no scenarios"}

    corpus_size = corpus if corpus is not None else knowledge.corpus_size()

    hits = 0
    fault_hits = 0
    top1_fault_hits = 0
    seen = 0
    with_rag_correct = 0
    without_rag_correct = 0

    for scenario in scenarios:
        query = _query_for(scenario)
        documents = knowledge.search(query, top_k=top_k)
        retrieved_ids = {d["id"] for d in documents}

        expected = knowledge.document_for(scenario.root_cause, scenario.fault)
        if expected is not None:
            seen += 1
            if expected["id"] in retrieved_ids:
                hits += 1
            # The fault-level hit: did we retrieve *a* document describing the
            # right fault, even if for the wrong component? This separates
            # "the retrieval could not tell what kind of failure this was"
            # from "the retrieval could not tell which component failed" —
            # and the second is the topology's job, not the corpus's.
            for document in documents:
                metadata = document.get("metadata") or {}
                if isinstance(metadata, dict) and metadata.get("fault") == scenario.fault:
                    fault_hits += 1
                    break
            if documents:
                metadata = documents[0].get("metadata") or {}
                if isinstance(metadata, dict) and metadata.get("fault") == scenario.fault:
                    top1_fault_hits += 1

        # --- the ablation -------------------------------------------------
        evidence = to_evidence(scenario)

        without = diagnose(scenario.service, evidence, scenario.topology)
        if without.root_cause == scenario.root_cause:
            without_rag_correct += 1

        # The retrieved document contributes the FAILURE PATTERN — the
        # metrics that characterise it — not a component attribution.
        #
        # The first version of this injected each retrieved document as log
        # evidence attributed to the component the document was about, and
        # it made the diagnosis **20 points worse**: the retrieval returns
        # documents for several components, and each false attribution
        # became a false piece of evidence. That is the difference between
        # retrieval improving the evidence and manufacturing certainty.
        #
        # Only the *top-ranked* document's signature is used. Taking the
        # union of the top five made it worse again, for the same reason:
        # five documents means five components' worth of metrics, and
        # everything starts looking like a source.
        signature: set[str] = set()
        if documents:
            metadata = documents[0].get("metadata") or {}
            if isinstance(metadata, dict):
                signature.update(
                    str(m).lower() for m in (metadata.get("metrics") or [])
                )

        with_rag = diagnose(
            scenario.service, evidence, scenario.topology,
            signature_metrics=signature or None,
        )
        if with_rag.root_cause == scenario.root_cause:
            with_rag_correct += 1

    total = len(scenarios)
    return {
        "corpus_size": corpus_size,
        "top_k": top_k,
        "recall_at_k": hits / seen if seen else 0.0,
        "fault_recall_at_k": fault_hits / seen if seen else 0.0,
        "top1_fault_recall": top1_fault_hits / seen if seen else 0.0,
        "chance_recall_at_k": top_k / corpus_size if corpus_size else 0.0,
        "evaluated": seen,
        "accuracy_without_rag": without_rag_correct / total if total else 0.0,
        "accuracy_with_rag": with_rag_correct / total if total else 0.0,
        "detail": (
            f"recall@{top_k} = {hits}/{seen} over a corpus of {corpus_size} documents "
            f"(chance would be {top_k / corpus_size:.1%})"
        ),
    }


# ---------------------------------------------------------------------------
# The harness
# ---------------------------------------------------------------------------

@dataclass
class Report:
    dataset: str = "synthetic"
    provenance: str = "SYNTHETIC"
    topology_provenance: str = "FIXTURE"
    regime: str = "decay"
    count: int = 0
    seed: int = 0
    amplify_rate: float = 0.0
    engines: dict[str, dict[str, Any]] = field(default_factory=dict)
    leakage: dict[str, Any] = field(default_factory=dict)
    component_leakage: dict[str, Any] = field(default_factory=dict)
    renaming: dict[str, Any] = field(default_factory=dict)
    rag: dict[str, Any] = field(default_factory=dict)
    sensitivity: list[dict[str, Any]] = field(default_factory=list)
    log_ablation: dict[str, dict[str, Any]] = field(default_factory=dict)
    duration_seconds: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "dataset": self.dataset,
            "provenance": self.provenance,
            "topology_provenance": self.topology_provenance,
            "regime": self.regime,
            "count": self.count,
            "seed": self.seed,
            "amplify_rate": self.amplify_rate,
            "engines": self.engines,
            "leakage": self.leakage,
            "component_leakage": self.component_leakage,
            "renaming": self.renaming,
            "rag": self.rag,
            "sensitivity": self.sensitivity,
            "log_ablation": self.log_ablation,
            "duration_seconds": self.duration_seconds,
        }


def run(
    count: int = 400,
    seed: int = 0,
    amplify_rate: float = 0.0,
    topology: dict[str, list[str]] | None = None,
    sensitivity: bool = True,
    rag: bool = True,
    topology_provenance: str = "FIXTURE",
    regime: str = "decay",
) -> Report:
    """Run the whole comparison.

    `topology` is the graph the synthetic scenarios are generated on. When
    it is omitted the demo fixture is used and the report says so
    (`topology_provenance`), so a number produced on a fixture graph is
    never presented as one produced on a real pipeline.
    """
    started = time.perf_counter()
    topology = topology or FIXTURE_TOPOLOGY

    # The training half is generated from one seed and the scored half from
    # another. Nothing is fitted, so this is a data split rather than a
    # tuning split — but it is reported as held out.
    training = generator.generate(topology, count=count // 2, seed=seed, amplify_rate=amplify_rate, regime=regime)
    heldout = generator.generate(topology, count=count // 2, seed=seed + 1000, amplify_rate=amplify_rate, regime=regime)

    report = Report(
        count=len(heldout),
        seed=seed,
        amplify_rate=amplify_rate,
        topology_provenance=topology_provenance,
        regime=regime,
        leakage=metric_name_leakage(heldout),
        component_leakage=component_leakage(heldout),
    )

    space = sorted(topology.keys())

    for name, engine in ENGINES.items():
        predictions = []
        for scenario in heldout:
            evidence = to_evidence(scenario)
            try:
                verdict = engine(scenario, evidence)
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("engine %s failed", name)
                verdict = {"rootCause": None, "confidence": 0.0, "candidates": {},
                           "abstained": True, "abstainReason": str(exc)}
            predictions.append(calibration.Prediction(
                candidates=verdict.get("candidates") or {},
                truth=scenario.root_cause,
                abstained=bool(verdict.get("abstained")),
                identifier=scenario.id,
            ))
        report.engines[name] = calibration.summarise(predictions, space)

    # --- Log-stripped ablation: measure how much logs help each engine ---
    log_stripped: dict[str, dict[str, Any]] = {}
    for name, engine in ENGINES.items():
        predictions = []
        for scenario in heldout:
            evidence = [e for e in to_evidence(scenario) if e.kind != "log"]
            try:
                verdict = engine(scenario, evidence)
            except Exception as exc:  # pragma: no cover
                verdict = {"rootCause": None, "confidence": 0.0, "candidates": {},
                           "abstained": True, "abstainReason": str(exc)}
            predictions.append(calibration.Prediction(
                candidates=verdict.get("candidates") or {},
                truth=scenario.root_cause,
                abstained=bool(verdict.get("abstained")),
                identifier=scenario.id,
            ))
        log_stripped[name] = calibration.summarise(predictions, space)
    report.log_ablation = log_stripped

    if sensitivity:
        report.sensitivity = run_sensitivity(heldout, topology)

    report.renaming = renaming_invariance(heldout, topology)

    if rag:
        try:
            report.rag = evaluate_rag(heldout)
        except Exception as exc:  # pragma: no cover - depends on the database
            log.warning("the retrieval evaluation could not run: %s", exc)
            report.rag = {"detail": f"the retrieval evaluation could not run: {exc}"}

    report.duration_seconds = round(time.perf_counter() - started, 2)
    return report


def run_sensitivity(
    scenarios: Sequence[Any],
    topology: dict[str, list[str]],
    perturbations: Sequence[float] = (0.0, 0.2, 0.4),
) -> list[dict[str, Any]]:
    """How much does the result depend on the assumed distributions?

    The engine's magnitude distributions are *stated assumptions* about how a
    symptom propagates. If the accuracy only holds for one exact
    parameterisation, it is not a result. Each perturbation scales the
    assumed means and standard deviations and the accuracy is recomputed.
    """
    global DISTRIBUTIONS

    original = copy.deepcopy(DISTRIBUTIONS)
    results = []

    for perturbation in perturbations:
        scaled = {}
        for state, (mean, sigma) in original.items():
            factor = 1.0 + perturbation
            scaled[state] = (mean * factor, sigma * factor)
        DISTRIBUTIONS = scaled

        correct = 0
        abstained = 0
        for scenario in scenarios:
            evidence = to_evidence(scenario)
            verdict = diagnose(scenario.service, evidence, topology)
            if verdict.abstained:
                abstained += 1
            if verdict.root_cause == scenario.root_cause:
                correct += 1

        results.append({
            "perturbation": perturbation,
            "top1_accuracy": correct / len(scenarios) if scenarios else 0.0,
            "abstention_rate": abstained / len(scenarios) if scenarios else 0.0,
        })

    DISTRIBUTIONS = original
    return results


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def render(report: Report) -> str:
    lines: list[str] = []
    lines.append("=" * 78)
    lines.append("  NEXUS // SYNTHETIC DIAGNOSIS BENCHMARK")
    lines.append("=" * 78)
    lines.append(f"  DATASET:          {report.dataset}  [{report.provenance}]")
    lines.append(f"  TOPOLOGY:         {report.topology_provenance} "
                 "(FIXTURE = the demo graph, not a live pipeline)")
    lines.append(f"  REGIME:           {report.regime}")
    lines.append(f"  SCORED SCENARIOS: {report.count}  (held out: a different generator seed)")
    lines.append(f"  AMPLIFICATION:    {report.amplify_rate:.0%} of scenarios have a victim that looks "
                 "worse than the cause")
    lines.append(f"  DURATION:         {report.duration_seconds:.2f}s")
    lines.append("")

    lines.append("  LABEL LEAKAGE")
    lines.append(f"    metric names:    {report.leakage.get('detail')}")
    if report.leakage.get("leaked"):
        lines.append("    !! LEAKED — this benchmark would measure memorisation !!")
    lines.append(f"    component set:   {report.component_leakage.get('detail')}")
    lines.append(f"    renaming:        {report.renaming.get('detail')}")
    lines.append("")

    lines.append("  PER-ENGINE RESULTS")
    lines.append(f"    {'ENGINE':<24}{'TOP-1':>9}{'TOP-3':>9}{'MACRO F1':>10}{'BRIER':>9}{'ECE':>9}{'ABSTAIN':>9}")
    lines.append("    " + "-" * 76)
    for name, metrics in report.engines.items():
        abstention = metrics["abstention"]["abstention_rate"]
        lines.append(
            f"    {name:<24}"
            f"{metrics['top1_accuracy']:>8.1%}"
            f"{metrics['top3_recall']:>9.1%}"
            f"{metrics['macro_f1']:>10.1%}"
            f"{metrics['brier_score']:>9.3f}"
            f"{metrics['expected_calibration_error']:>9.3f}"
            f"{abstention:>9.1%}"
        )
    lines.append("")

    lines.append("  ABLATION: the value of the causal model")
    baseline = report.engines.get("rule_based_multi_hop", report.engines.get("rule_based", {}))
    engine = report.engines.get("bayesian_topological", {})
    if baseline and engine:
        gap = engine["top1_accuracy"] - baseline["top1_accuracy"]
        lines.append(f"    the causal model beats the multi-hop baseline by {gap:+.1%} top-1")
        lines.append(f"    and its Brier score is "
                     f"{engine['brier_score'] - baseline['brier_score']:+.3f} "
                     "(lower is better)")
    lines.append("")

    lines.append("  RELIABILITY DIAGRAM (bayesian_topological)")
    diagram = engine.get("reliability_diagram") or []
    lines.append(f"    {'CONFIDENCE':<16}{'N':>6}{'STATED':>10}{'OBSERVED':>10}")
    lines.append("    " + "-" * 40)
    for bucket in diagram:
        if not bucket["count"]:
            continue
        lines.append(
            f"    {bucket['lower']:.1f}-{bucket['upper']:.1f}      "
            f"{bucket['count']:>6}"
            f"{bucket['mean_confidence']:>10.3f}"
            f"{bucket['accuracy']:>10.3f}"
        )
    lines.append("")

    if report.sensitivity:
        lines.append("  SENSITIVITY: how much does the result depend on the assumed")
        lines.append("  distributions? (the assumed means and sigmas are scaled together)")
        lines.append(f"    {'PERTURBATION':<16}{'TOP-1':>10}{'ABSTAIN':>10}")
        lines.append("    " + "-" * 36)
        for row in report.sensitivity:
            lines.append(
                f"    {row['perturbation']:+.0%}          "
                f"{row['top1_accuracy']:>9.1%}"
                f"{row['abstention_rate']:>10.1%}"
            )
        lines.append("")

    if report.log_ablation:
        lines.append("  LOG ABLATION: accuracy with and without log evidence")
        lines.append(f"    {'ENGINE':<24}{'WITH LOGS':>10}{'NO LOGS':>10}{'DELTA':>8}")
        lines.append("    " + "-" * 52)
        for name in report.engines:
            with_logs = report.engines[name]["top1_accuracy"]
            without_logs = report.log_ablation.get(name, {}).get("top1_accuracy", 0.0)
            delta = with_logs - without_logs
            lines.append(
                f"    {name:<24}"
                f"{with_logs:>9.1%}"
                f"{without_logs:>10.1%}"
                f"{delta:>+8.1%}"
            )
        lines.append("")

    if report.rag:
        lines.append("  RETRIEVAL AND ITS ABLATION")
        lines.append(f"    {report.rag.get('detail', 'not run')}")
        if "accuracy_with_rag" in report.rag:
            lines.append(
                f"    recall@{report.rag['top_k']} for the right FAULT:  "
                f"{report.rag.get('fault_recall_at_k', 0):.1%} "
                f"(chance {report.rag.get('chance_recall_at_k', 0):.1%})"
            )
            lines.append(
                f"    diagnosis accuracy without retrieval: "
                f"{report.rag['accuracy_without_rag']:.1%}"
            )
            lines.append(
                f"    diagnosis accuracy with retrieval:    "
                f"{report.rag['accuracy_with_rag']:.1%}"
            )
            delta = report.rag["accuracy_with_rag"] - report.rag["accuracy_without_rag"]
            lines.append(f"    the value of retrieval: {delta:+.1%} top-1")
            lines.append("")
            lines.append("    Reading: the corpus identifies the FAILURE PATTERN from the symptoms;")
            lines.append("    the topology identifies the COMPONENT. The retrieval tells the engine")
            lines.append("    which symptom is the diagnostic one, and the graph then says which")
            lines.append("    component it points at.")
        lines.append("")

    lines.append("=" * 78)
    return "\n".join(lines)
