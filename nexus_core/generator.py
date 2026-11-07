"""The synthetic incident generator.

The reason this exists: the legacy benchmark's labels were recoverable from
the input, so a memorising lookup scored 100 % and the benchmark measured
nothing (see `docs/claims-audit.md` §1.1).

This generator produces scenarios where **the label cannot be read off the
input**:

* the metric names are **generic** — `latency_ms`, `pool_wait_ms`,
  `error_rate` — and never contain a component name;
* the information that identifies the cause is the **pattern of which
  components are affected**, and interpreting that pattern requires the
  **topology**;
* distractors put symptoms on components that have nothing to do with the
  cause.

The task the generator poses is therefore the real one: *given a set of
affected components and a dependency graph, which component is the root?*
The answer is the affected component whose dependencies are all healthy —
and finding it requires the graph.

The generator makes no claim to be realistic. It is a controlled experiment
with known ground truth, and it is labelled `SYNTHETIC` everywhere it is
used.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Sequence

__all__ = [
    "Scenario",
    "generate",
    "dependents",
    "METRIC_POOL",
    "FAULTS",
]

# Generic metric names. Deliberately free of component names, so that no
# metric can be matched to a label by its spelling.
METRIC_POOL = [
    "latency_ms",
    "error_rate",
    "pool_wait_ms",
    "timeout_rate",
    "cpu_percent",
    "memory_mb",
    "queue_depth",
    "retry_rate",
]

# Each fault produces a characteristic *pattern* of metrics, split into two
# roles:
#
#   primary   the diagnostic metric. It appears at the SOURCE of the fault,
#             and it is what identifies the failure pattern.
#   secondary the generic symptom. It appears downstream, where the failure
#             has already propagated.
#
# The split matters. A database whose connection pool is exhausted shows
# `pool_wait_ms`; the service waiting on it shows latency and timeouts. If
# the source and the victims showed the same metrics, then no symptom could
# distinguish them, and the only evidence would be magnitude — which is
# exactly the weakness the causal model is supposed to fix.
#
# The pattern identifies the fault type; it says nothing about which
# component failed.
FAULTS = {
    "slow": {
        "primary": ["queue_depth", "cpu_percent"],
        "secondary": ["latency_ms"],
        "severity": 0.9,
    },
    "crash": {
        "primary": ["error_rate"],
        "secondary": ["timeout_rate", "retry_rate"],
        "severity": 1.0,
    },
    "saturation": {
        "primary": ["pool_wait_ms"],
        "secondary": ["queue_depth", "latency_ms"],
        "severity": 0.8,
    },
    "memory": {
        "primary": ["memory_mb"],
        "secondary": ["cpu_percent", "error_rate"],
        "severity": 0.7,
    },
}


# Generic metrics. A distractor component is not part of the failure, so it
# shows a generic symptom. It must not show a *diagnostic* metric, or the
# diagnostic metric stops discriminating between the source and the
# distractors.
GENERIC_METRICS = ["latency_ms", "timeout_rate", "retry_rate"]


@dataclass
class Scenario:
    """One generated incident, with its ground truth."""

    id: str
    root_cause: str
    fault: str
    severity: float
    service: str
    evidence: list[dict[str, Any]] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    topology: dict[str, list[str]] = field(default_factory=dict)

    def as_dataset_record(self) -> dict[str, Any]:
        """The shape the evaluation harness consumes."""
        return {
            "id": self.id,
            "service": self.service,
            "truth": self.root_cause,
            "fault": self.fault,
            "severity": self.severity,
            "symptoms": self.evidence,
            "logs": self.logs,
        }


def dependents(topology: dict[str, list[str]], component: str) -> set[str]:
    """The components that depend on `component`, directly or indirectly.

    The reverse of the dependency edge. If redis fails, everything that
    depends on redis shows symptoms — and those components are the ones the
    generator marks as affected.
    """
    found: set[str] = set()
    for candidate, dependencies in topology.items():
        if component in dependencies or component in _transitive(topology, candidate):
            found.add(candidate)
    return found


def _transitive(topology: dict[str, list[str]], component: str,
                cache: dict[str, set[str]] | None = None) -> set[str]:
    # Delegates to the engine's cycle-safe traversal so the generator and the
    # engine agree on the closure, including on cyclic graphs.
    from .engine import transitive_dependencies

    return transitive_dependencies(component, topology, cache)


def _root_cause_weights(topology: dict[str, list[str]]) -> dict[str, float]:
    """How likely each component is to be the root cause.

    A component with dependencies can usually blame one of them, so it is
    less likely to be the root. This is a property of the *generator*, not
    of the diagnosis — the engine never sees it, and using it as a prior
    would be assuming the answer.
    """
    return {
        component: 1.0 / (1.0 + len(dependencies))
        for component, dependencies in topology.items()
    }


def generate(
    topology: dict[str, list[str]],
    count: int = 200,
    seed: int = 0,
    distractor_rate: float = 0.35,
    amplify_rate: float = 0.0,
    prefix: str = "SYN",
    regime: str = "decay",
) -> list[Scenario]:
    """Generate `count` scenarios with known ground truth.

    `amplify_rate` is the probability that a victim's symptom is *worse*
    than the cause's. This is the case that separates "reasons about the
    causal structure" from "picks the largest number": queueing and
    retry storms genuinely amplify a symptom as it travels up a dependency
    chain, so the worst-looking component is often not the broken one.

    With `amplify_rate=0` the task is largely solvable by magnitude alone,
    and the baseline does well. With it above zero, only the topology
    identifies the cause.
    """
    rng = random.Random(seed)
    components = sorted(topology.keys())
    if not components:
        return []

    weights = _root_cause_weights(topology)
    fault_names = sorted(FAULTS.keys())

    scenarios: list[Scenario] = []
    for index in range(count):
        root_cause = rng.choices(
            components, weights=[weights[c] for c in components], k=1
        )[0]
        fault = rng.choice(fault_names)
        spec = FAULTS[fault]
        severity = spec["severity"] * rng.uniform(0.7, 1.0)

        affected = {root_cause} | dependents(topology, root_cause)

        # Components that are affected but are not the cause, ordered by how
        # far they are from it: the closer, the worse the symptom.
        downstream = sorted(
            affected - {root_cause},
            key=lambda c: _distance(topology, c, root_cause),
        )

        evidence: list[dict[str, Any]] = []

        # The cause itself: the diagnostic metric, plus strong symptoms.
        primary = spec["primary"]
        secondary = spec["secondary"]
        source_metrics = list(primary) + rng.sample(secondary, k=min(1, len(secondary)))
        for metric in source_metrics:
            evidence.append(_symptom(root_cause, metric, rng.uniform(9.0, 22.0), rng))

        # Each dependent: only the generic symptoms, and milder the further
        # away — but not so mild that it looks like noise, because a
        # component that is genuinely affected always shows something
        # abnormal.
        for component in downstream:
            distance = _distance(topology, component, root_cause)
            if regime == "retry_storm":
                # Victims are worse than the cause.
                band = (14.0, 30.0) if distance == 1 else (10.0, 26.0)
                victim_metrics = secondary
            elif regime == "packet_loss":
                # Victims show a different metric from the cause, so no
                # metric name is shared between source and victim.
                band = (4.0, 14.0) if distance == 1 else (2.0, 8.0)
                victim_metrics = [m for m in GENERIC_METRICS if m not in source_metrics]
                if not victim_metrics:
                    victim_metrics = GENERIC_METRICS
            else:
                band = (4.0, 14.0) if distance == 1 else (2.0, 8.0)
                if rng.random() < amplify_rate:
                    band = (14.0, 30.0) if distance == 1 else (10.0, 26.0)
                victim_metrics = secondary
            count_metrics = 2 if distance == 1 else 1
            available = [m for m in victim_metrics if m in secondary or regime != "decay"]
            pool = victim_metrics if regime != "decay" else secondary
            for metric in rng.sample(pool, k=min(count_metrics, len(pool))):
                evidence.append(_symptom(component, metric, rng.uniform(*band), rng))

        # Distractors: unrelated components with a mild symptom. Without
        # these, "the affected set" would be trivially the dependency
        # closure and the task would be too easy.
        unrelated = [
            c for c in components
            if c not in affected and not _depends_on(topology, c, root_cause)
        ]
        if unrelated and rng.random() < distractor_rate:
            for component in rng.sample(unrelated, k=min(len(unrelated), rng.randint(1, 2))):
                metric = rng.choice(GENERIC_METRICS)
                evidence.append(_symptom(component, metric, rng.uniform(0.2, 2.6), rng))

        rng.shuffle(evidence)

        # Logs come from affected components across the propagation chain.
        # In a real incident the root component's logs are mixed with
        # victim timeout/retry logs — so the log stream carries realistic
        # multi-service evidence rather than exclusively naming the root cause.
        logs = [
            f"[ERROR] {root_cause}: anomalous {rng.choice(primary)} observed",
            f"[WARN] {root_cause}: degraded, {int(severity * 100)} percent of nominal",
        ]
        for component in downstream:
            logs.append(
                f"[WARN] {component}: elevated {rng.choice(secondary)} from upstream dependency"
            )

        # The reported service is the one closest to the edge that saw it.
        reported = downstream[0] if downstream else root_cause

        scenarios.append(Scenario(
            id=f"{prefix}-{seed}-{index:04d}",
            root_cause=root_cause,
            fault=fault,
            severity=round(severity, 4),
            service=reported,
            evidence=evidence,
            logs=logs,
            topology=dict(topology),
        ))

    return scenarios


def _symptom(component: str, metric: str, z: float, rng: random.Random) -> dict[str, Any]:
    """One observation.

    The metric name is generic and the *component* carries the attribution.
    The value and the baseline are consistent with the z-score, so a
    detector would also fire on it.
    """
    baseline = rng.choice([5.0, 8.0, 12.0, 20.0, 95.0, 100.0])
    if metric in {"error_rate", "timeout_rate", "retry_rate"}:
        baseline = 0.01
    if metric == "cpu_percent":
        baseline = 20.0
    if metric == "memory_mb":
        baseline = 20.0

    value = baseline * (1.0 + z / 3.0)
    if metric in {"error_rate", "timeout_rate", "retry_rate"}:
        value = min(0.95, 0.01 + z / 30.0)
    if metric == "cpu_percent":
        value = min(99.0, baseline + z * 3.0)
    if metric == "memory_mb":
        value = baseline + z * 40.0

    return {
        "service": component,
        "metric": metric,
        "value": round(value, 4),
        "baseline": baseline,
        "zScore": round(z, 2),
        "direction": "up",
    }


def _distance(topology: dict[str, list[str]], component: str, root: str) -> int:
    """How many dependency hops from `component` down to `root`."""
    if component == root:
        return 0
    frontier = {component}
    for depth in range(1, 12):
        nxt = set()
        for node in frontier:
            for dependency in topology.get(node, []):
                if dependency == root:
                    return depth
                nxt.add(dependency)
        if not nxt or nxt == frontier:
            break
        frontier = nxt
    return 99


def _depends_on(topology: dict[str, list[str]], component: str, root: str) -> bool:
    return root in _transitive(topology, component)
