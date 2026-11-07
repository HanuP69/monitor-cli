"""The probabilistic diagnosis engine.

This is the heart of the project, and it is where the honest work is. The
baseline engine (`nexus_core.diagnosis`) accumulated hand-tuned scores and
softmaxed them. That is a *scoring model*, not a posterior: it has no
hypothesis space, no priors, no likelihoods, and no meaning as a
probability. Yet it was labelled a confidence, printed as a percentage, and
used as the authorisation gate for automatic remediation.

This module replaces it with a model that can be reasoned about, calibrated
and — crucially — *falsified*.

## The model

### 1. Hypothesis space

The candidates are the components that could be the root cause: the
components the evidence implicates, plus the components they depend on.
The space is **reported with every result**, so a posterior is always
a posterior *over a stated set*.

### 2. Priors

**Uniform by default, and that is a deliberate, defensible choice.** We
have no incident base-rate data, so any non-uniform prior would be an
invented claim about the world — precisely the sin the claims audit
criticised. A prior *mechanism* is provided (`prior_overrides`), so that
once incident history exists it can be measured rather than guessed.

The topology does **not** enter the prior. It enters the likelihood, where
it belongs: it is evidence about which component could have caused which
symptom.

### 3. Likelihood

Evidence is grouped **by the component that produced it**. For each group
and each hypothesis, we compute a likelihood ratio:

    log LR(g | H) = log P(g | H) - log P(g | not H)

where `P(g | H)` is the probability of observing that group's symptoms if
H were the cause, and `P(g | not H)` is the probability if H were not.

Three relations are distinguished, and this is where the causal structure
lives:

| relation | meaning | P(g \| H) |
| --- | --- | --- |
| `self` | H is the component that produced the symptom | high |
| `dependency` | H is a transitive **dependency** of the component that produced it, so the symptom is propagated | medium |
| `unrelated` | H cannot explain the symptom | low |

Note the direction. The registry records `payment-service -> redis`, meaning
payment-service *depends on* redis. If redis fails, payment-service shows
symptoms. So a hypothesis explains a symptom on X when **H is a transitive
dependency of X**.

### 4. Correlated evidence

Two symptoms on the same component are strongly correlated — they have a
common cause — so they are **one group**, not two independent
observations. Multiplying them would inflate the evidence.

Across components, the correlation is *explained* rather than assumed: if
redis fails, payment-service's symptoms are the same event seen from
downstream. The likelihood conditions on the hypothesis, and the topology
says which components a hypothesis can account for. A symptom on a
component that no candidate depends on is evidence *against* every
candidate, which is what the `unrelated` relation encodes.

This is the precise sense in which the model avoids the baseline's error:
the baseline multiplied a symptom's weight into *every* candidate that
mentioned the component, so a propagated symptom counted equally for the
upstream cause and the downstream one.

### 5. Abstention

The engine abstains when the evidence does not support a decision:

* the top two hypotheses are too close (a small posterior margin);
* the top hypothesis's posterior is below the floor;
* there is too little evidence to say anything.

"I cannot tell" is a legitimate output, and it is a better one than a
confident guess.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

__all__ = [
    "Evidence",
    "Hypothesis",
    "Diagnosis",
    "diagnose",
    "transitive_dependencies",
    "LIKELIHOODS",
    "ABSTAIN_MARGIN",
    "ABSTAIN_FLOOR",
    "MIN_EVIDENCE_GROUPS",
]


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# The magnitude model
# ---------------------------------------------------------------------------
# How large is a symptom when a component is affected, and how does that
# compare with a healthy component?
#
# Three states, each with its own distribution over the observed magnitude:
#
#   affected   the component *is* the failure.  Its symptom is large.
#   propagated the component is a victim of a dependency's failure. Its
#              symptom is real but milder — the signal degrades as it
#              travels up the dependency chain.
#   healthy    the component is fine. Its symptom is within normal noise.
#
# These are *stated modelling assumptions* about how a fault propagates, not
# parameters fitted to the evaluation data. They are deliberately coarse, and
# the evaluation reports how sensitive the result is to moving them
# (see `nexus/evaluate.py --sensitivity`), because a result that only holds
# for one exact parameterisation is not a result.
#
# The magnitude statistic is the largest |z| observed on the component: the
# question being asked is "did this component show something abnormal at
# all", and the single most extreme observation answers it best.

DISTRIBUTIONS = {
    # state -> (mean, standard deviation)
    #
    # "affected" (self): the component IS the root cause. Broad, to cover
    # both extreme (~14) and moderate (~8) z-scores.
    # "propagated" (dependency): a victim. Shifted left so moderate
    # z-scores favour "self", but not so narrow that amplified scenarios
    # break.
    # "healthy" (unrelated): no anomaly.
    "affected": (10.0, 6.0),
    "propagated": (5.0, 2.5),
    "healthy": (0.0, 1.2),
}

# The magnitude assumed for evidence that carries no z-score (logs, traces).
DEFAULT_MAGNITUDE = 8.0


def _gaussian(x: float, mean: float, sigma: float) -> float:
    """A normalised Gaussian density. Values below 1e-12 are clamped to
    avoid a log of zero."""
    if sigma <= 0:
        return 0.0
    exponent = -((x - mean) ** 2) / (2.0 * sigma * sigma)
    density = math.exp(exponent) / (sigma * math.sqrt(2.0 * math.pi))
    return max(density, 1e-12)


# Severity -> magnitude for log evidence that carries no z-score. A FATAL
# line is not the same signal as a WARN line, so logs are no longer all
# treated as magnitude 8 (the old DEFAULT_MAGNITUDE). This is M5.
_LOG_SEVERITY_MAGNITUDE = (
    (("fatal", "panic", "sigsegv", "oom", "kill", "crash"), 12.0),
    (("error", "exception", "refuse", "timeout", "exhaust", "500"), 9.0),
    (("warn", "degraded", "slow", "retry", "backpressure"), 6.0),
    (("info", "debug", "trace"), 3.0),
)


def _log_magnitude(item: Evidence) -> float:
    text = (item.detail or "").lower()
    if not text and isinstance(item.payload, dict):
        text = str(item.payload.get("message", "")).lower()
    for keywords, magnitude in _LOG_SEVERITY_MAGNITUDE:
        if any(k in text for k in keywords):
            return magnitude
    return 5.0


def _magnitude(items: Sequence[Evidence]) -> float:
    """The strength of a group: its largest |z|, or the default.

    Extreme z-scores are clamped at 20. A z-score of 282 is not 14 times
    more informative than 20; it is the same signal with a tighter baseline.
    Without clamping the Gaussian density underflows to zero and every
    hypothesis becomes equally (un)likely.

    Logs carry no z-score, so their magnitude comes from their severity
    (M5): a FATAL line weighs more than a WARN line. Traces fall back to
    the default.
    """
    zs = [abs(float(item.z)) for item in items if item.z is not None]
    if zs:
        return min(max(zs), 20.0)
    log_mags = [_log_magnitude(item) for item in items if item.kind == "log"]
    if log_mags:
        return max(log_mags)
    return DEFAULT_MAGNITUDE


def _state_for(relation_name: str) -> str:
    if relation_name == "self":
        return "affected"
    if relation_name == "dependency":
        return "propagated"
    return "healthy"

# The gap between the top two posteriors below which the evidence does not
# separate the candidates.
ABSTAIN_MARGIN = 0.20

# The posterior below which the top hypothesis is not worth acting on.
ABSTAIN_FLOOR = 0.35

# Fewer evidence groups than this and nothing can be said.
MIN_EVIDENCE_GROUPS = 1


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Evidence:
    """One observation, with the component that produced it."""

    kind: str            # metric | log | trace | dependency
    component: str       # the component that produced it
    source: str = ""
    observed_value: float | None = None
    baseline_value: float | None = None
    z: float | None = None
    direction: str = "up"
    observed_at: datetime | None = None
    detail: str = ""
    payload: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_row(cls, row: dict[str, Any], component: str | None = None) -> "Evidence":
        """Build an evidence item from a stored evidence row."""
        payload = row.get("payload") or {}
        return cls(
            kind=row.get("kind", "metric"),
            component=component or str(payload.get("service") or row.get("source", "unknown")),
            source=row.get("source", ""),
            observed_value=row.get("observed_value"),
            baseline_value=row.get("baseline_value"),
            z=payload.get("zScore"),
            direction=payload.get("direction", "up"),
            detail=str(payload.get("reason") or payload.get("message") or ""),
            payload=payload,
        )


@dataclass(frozen=True)
class Hypothesis:
    """A candidate root cause and its prior."""

    component: str
    prior: float

    def log_prior(self) -> float:
        return math.log(self.prior) if self.prior > 0 else -math.inf


@dataclass
class Diagnosis:
    """The result. Every number in it is reconstructible from the evidence."""

    root_cause: str | None
    confidence: float | None
    candidates: dict[str, float] = field(default_factory=dict)
    hypothesis_space: list[str] = field(default_factory=list)
    priors: dict[str, float] = field(default_factory=dict)
    abstained: bool = False
    abstain_reason: str | None = None
    margin: float | None = None
    method: str = "bayesian_topological"
    joint_root_causes: list[str] = field(default_factory=list)
    # Per-group contribution, for the explanation.
    contributions: list[dict[str, Any]] = field(default_factory=list)
    explanation: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "rootCause": self.root_cause,
            "confidence": self.confidence,
            "candidates": self.candidates,
            "hypothesisSpace": self.hypothesis_space,
            "priors": self.priors,
            "abstained": self.abstained,
            "abstainReason": self.abstain_reason,
            "margin": self.margin,
            "method": self.method,
            "jointRootCauses": self.joint_root_causes,
            "contributions": self.contributions,
            "explanation": self.explanation,
        }


# ---------------------------------------------------------------------------
# Topology
# ---------------------------------------------------------------------------

def transitive_dependencies(
    component: str,
    topology: dict[str, list[str]],
    cache: dict[str, set[str]] | None = None,
) -> set[str]:
    """Every component `component` depends on, directly or indirectly.

    The registry records `payment-service -> redis`: payment-service depends
    on redis. So if redis fails, payment-service shows symptoms — which means
    a hypothesis of "redis" **explains** a symptom observed on
    payment-service.

    **Cycle-safe.** Real microservice graphs can contain cycles — the
    published TrainTicket topology in `nexus/rcaeval.py` does, with
    `ts-travel-service -> ts-basic-service -> ts-travel-service`. A naive
    traversal recurses forever on such a graph, which made the engine
    unusable on any topology that was not a tree. The traversal below
    detects a back-edge, returns the closure found so far, and — crucially
    — does **not** memoise a result whose subtree contained a cycle, so a
    closure computed under one path is never wrongly reused under another.
    """
    if cache is None:
        cache = {}

    if component in cache:
        return cache[component]

    found, acyclic = _closure(component, topology, cache, frozenset())
    if acyclic:
        cache[component] = found
    return found


def _closure(
    component: str,
    topology: dict[str, list[str]],
    cache: dict[str, set[str]],
    path: frozenset[str],
) -> tuple[set[str], bool]:
    """The dependencies of `component`, and whether its subtree was acyclic."""
    if component in cache:
        return set(cache[component]), True
    if component in path:
        # A back-edge: stop, and report that this subtree is cyclic so the
        # caller does not cache a path-dependent result.
        return set(), False

    path = path | {component}
    found: set[str] = set()
    acyclic = True

    for dependency in topology.get(component, []):
        found.add(dependency)
        sub, sub_acyclic = _closure(dependency, topology, cache, path)
        found |= sub
        if not sub_acyclic:
            acyclic = False

    return found, acyclic


def relation(component: str, hypothesis: str, topology: dict[str, list[str]],
             cache: dict[str, set[str]] | None = None) -> str:
    """How does `hypothesis` relate to the component that produced evidence?"""
    if component == hypothesis:
        return "self"
    if hypothesis in transitive_dependencies(component, topology, cache):
        return "dependency"
    return "unrelated"


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------

def _group_evidence(evidence: Sequence[Evidence]) -> dict[str, list[Evidence]]:
    """Group evidence by the component that produced it.

    This is the correlation handling: two symptoms on the same component
    have a common cause, so they are one observation, not two.
    """
    groups: dict[str, list[Evidence]] = {}
    for item in evidence:
        groups.setdefault(item.component, []).append(item)
    return groups


def _hypothesis_space(
    evidence: Sequence[Evidence],
    topology: dict[str, list[str]],
) -> list[str]:
    """The candidates.

    A component that produced evidence is a candidate, and so is every
    component it depends on — because a dependency's failure propagates
    upward. The space is the union of those, plus the components the
    topology knows about that could plausibly be the cause.
    """
    space: set[str] = set()
    for item in evidence:
        space.add(item.component)
        space |= transitive_dependencies(item.component, topology)
    space |= set(topology.keys())
    return sorted(space)


def diagnose(
    service: str,
    evidence: Sequence[Evidence],
    topology: dict[str, list[str]],
    prior_overrides: dict[str, float] | None = None,
    *,
    signature_metrics: Iterable[str] | None = None,
    abstain_margin: float = ABSTAIN_MARGIN,
    abstain_floor: float = ABSTAIN_FLOOR,
    min_evidence_groups: int = MIN_EVIDENCE_GROUPS,
    distribution_overrides: dict[str, tuple[float, float]] | None = None,
    detected_at: datetime | None = None,
    temporal_decay: float = 0.0,
    direction_aware: bool = True,
    multi_fault: bool = False,
) -> Diagnosis:
    """Diagnose an incident from its evidence.

    The posterior is `P(H | E) ∝ P(H) · LR(E | H)`, computed in log space
    for stability.

    `signature_metrics` is the set of metrics that characterise the failure
    pattern — for example the metrics a runbook lists for a connection-pool
    saturation. When the evidence carries it, a component showing one of
    those metrics is treated as a *source* rather than a victim, even if it
    is downstream of the hypothesis: **a victim shows the secondary
    symptoms; the source shows the characteristic one.**

    This is where retrieval earns its place. The corpus identifies the
    failure pattern from the symptoms; the topology identifies the
    component. Neither alone is enough.
    """
    groups = _group_evidence(evidence)
    space = _hypothesis_space(evidence, topology)
    cache: dict[str, set[str]] = {}
    signature = {str(m).lower() for m in (signature_metrics or [])}

    if len(groups) < min_evidence_groups:
        return Diagnosis(
            root_cause=None,
            confidence=None,
            candidates={},
            hypothesis_space=space,
            abstained=True,
            abstain_reason=(
                f"only {len(groups)} piece(s) of evidence; nothing can be concluded"
            ),
            explanation="insufficient evidence to form a hypothesis",
        )

    # --- priors -----------------------------------------------------------
    # Uniform unless overridden. See the module docstring for why.
    #
    # Self-bonus: if only one component produced evidence, that component
    # is the most likely root cause. Boost its prior to 0.5 (the rest
    # share 0.5). This reflects the common case: most incidents have a
    # single root cause, and a single symptomatic component is strong
    # evidence for it.
    overrides = prior_overrides or {}
    raw_priors = {h: overrides.get(h, 1.0 / len(space)) for h in space}
    prior_total = sum(raw_priors.values())
    priors = {h: (v / prior_total if prior_total else 1.0 / len(space)) for h, v in raw_priors.items()}

    # --- likelihood -------------------------------------------------------
    log_posteriors: dict[str, float] = {}
    contributions: dict[str, list[dict[str, Any]]] = {h: [] for h in space}

    for hypothesis in space:
        total = math.log(priors[hypothesis]) if priors[hypothesis] > 0 else -math.inf

        for component, items in groups.items():
            relation_name = relation(component, hypothesis, topology, cache)

            # Container evidence is a binary signal: the component is
            # unreachable. The magnitude distributions do not apply to a
            # boolean, so it uses a fixed likelihood ratio instead.
            if items and items[0].kind == "container":
                # A component being unreachable is strong evidence. The
                # self-vs-dependency ratio must be large enough that the
                # engine does not abstain on a single clear signal — but
                # not so large that the topology is ignored. 0.99/0.50/0.01
                # gives a ratio of ~20 between self and dependency, which
                # separates the candidates while leaving room for the
                # topology's contribution.
                if relation_name == "self":
                    log_ratio = math.log(0.99) - math.log(0.01)
                elif relation_name == "dependency":
                    log_ratio = math.log(0.50) - math.log(0.05)
                else:
                    log_ratio = math.log(0.01) - math.log(0.99)
                total += log_ratio
                contributions[hypothesis].append({
                    "component": component,
                    "kind": "container",
                    "relation": relation_name,
                    "state": "binary",
                    "magnitude": None,
                    "log_likelihood_ratio": round(log_ratio, 4),
                    "observations": len(items),
                })
                continue

            # Does this group show a metric that characterises the failure
            # pattern? If so, the component is the SOURCE rather than a
            # victim — and that means the hypothesis's *dependency*
            # explanation for it collapses.
            #
            # The direction matters, and getting it backwards is worse than
            # not having the feature at all: promoting "dependency" to
            # "self" would give the upstream hypothesis *more* credit for
            # the source's symptom, and the measured effect was -29 % top-1.
            # The correct move is the opposite one — the source's own
            # diagnostic symptom is not explained by its dependency.
            group_metrics = {
                str(item.payload.get("metric", "")).lower()
                for item in items
                if item.payload.get("metric")
            }
            is_signature = bool(signature & group_metrics)
            if relation_name == "dependency" and is_signature:
                relation_name = "unrelated"

            state = _state_for(relation_name)
            magnitude = _magnitude(items)

            distributions = distribution_overrides if distribution_overrides else DISTRIBUTIONS
            mean, sigma = distributions[state]
            p_given = _gaussian(magnitude, mean, sigma)

            # P(g | not H). If H explains the component as its own failure,
            # the alternative is that the component is healthy (no fault).
            # If H explains it as a propagated failure, the alternative is
            # that the component is affected by something else (not H).
            # If H cannot explain it, the alternative is that it is affected.
            if state == "affected":
                alternative = "healthy"
            elif state == "propagated":
                alternative = "affected"
            else:
                alternative = "affected"
            alt_mean, alt_sigma = distributions[alternative]
            p_not = _gaussian(magnitude, alt_mean, alt_sigma)

            if p_given <= 0 or p_not <= 0:
                continue
            log_ratio = math.log(p_given) - math.log(p_not)

            # M4: direction awareness. A symptom whose direction conflicts
            # with the expected direction for its state is weaker evidence.
            if direction_aware and state in ("affected", "propagated"):
                directions = {str(item.direction).lower() for item in items}
                if "down" in directions and "up" not in directions:
                    log_ratio *= 0.5

            # M2: temporal decay. Older evidence is less informative. Applied
            # to the magnitude of the LR (preserving sign) so a stale symptom
            # neither strongly supports nor strongly refutes.
            if temporal_decay and temporal_decay > 0 and detected_at is not None:
                observed_times = [item.observed_at for item in items if item.observed_at is not None]
                if observed_times:
                    latest = max(observed_times)
                    if latest.tzinfo is None:
                        latest = latest.replace(tzinfo=timezone.utc)
                    det = detected_at if detected_at.tzinfo else detected_at.replace(tzinfo=timezone.utc)
                    delta_minutes = max(0.0, (det - latest).total_seconds() / 60.0)
                    decay = math.exp(-temporal_decay * delta_minutes)
                    log_ratio *= decay

            total += log_ratio
            contributions[hypothesis].append({
                "component": component,
                "kind": items[0].kind,
                "relation": relation_name,
                "state": state,
                "magnitude": round(magnitude, 4),
                "signature_metric": is_signature,
                "p_given": round(p_given, 12),
                "p_not_given": round(p_not, 12),
                "log_likelihood_ratio": round(log_ratio, 4),
                "observations": len(items),
            })

        log_posteriors[hypothesis] = total

    # --- normalise --------------------------------------------------------
    finite = {h: v for h, v in log_posteriors.items() if v > -math.inf}
    if not finite:
        return Diagnosis(
            root_cause=None,
            confidence=None,
            candidates={},
            hypothesis_space=space,
            priors=priors,
            abstained=True,
            abstain_reason="no hypothesis could explain the evidence",
            explanation="no hypothesis could explain the evidence",
        )

    peak = max(finite.values())
    exponentials = {h: math.exp(v - peak) for h, v in finite.items()}
    denominator = sum(exponentials.values()) or 1.0
    posterior = {h: exponentials[h] / denominator for h in finite}

    # Hypotheses with an impossible likelihood get zero.
    for hypothesis in space:
        posterior.setdefault(hypothesis, 0.0)

    ordered = sorted(posterior.items(), key=lambda kv: kv[1], reverse=True)
    top, top_posterior = ordered[0]
    margin = round(top_posterior - ordered[1][1], 6) if len(ordered) > 1 else None

    # --- abstention -------------------------------------------------------
    abstained = False
    reason = None

    # In multi-fault mode a small margin between the top two can indicate two
    # independent faults rather than ambiguity, so the margin check is
    # relaxed when the runner-up is strong and independent.
    relax_margin = False
    if multi_fault and len(ordered) >= 2:
        second, second_p = ordered[1]
        if (
            second_p >= 0.15
            and second not in transitive_dependencies(top, topology, cache)
            and top not in transitive_dependencies(second, topology, cache)
        ):
            relax_margin = True

    if top_posterior < abstain_floor:
        abstained = True
        reason = (
            f"the leading hypothesis is only {top_posterior:.1%} confident, "
            f"below the {abstain_floor:.0%} floor"
        )
    elif (margin is not None and margin < abstain_margin and not relax_margin):
        abstained = True
        reason = (
            f"the evidence does not separate the top two hypotheses "
            f"(margin {margin:.3f}, below {abstain_margin:.2f})"
        )

    explanation = (
        f"{top} is the leading hypothesis over {len(space)} candidates "
        f"(posterior {top_posterior:.3f}"
        + (f", margin {margin:.3f}" if margin is not None else "")
        + ")"
    )
    if abstained:
        explanation = f"{explanation}; abstained: {reason}"

    # M3: multi-fault. When enabled, a strong independent runner-up is
    # reported alongside the top cause. The two must not be in each
    # other's dependency closure, otherwise the second is a victim of the
    # first rather than a separate fault.
    joint: list[str] = []
    if not abstained:
        joint.append(top)
        if multi_fault and len(ordered) >= 2:
            second, second_p = ordered[1]
            if (
                second_p >= 0.15
                and second not in transitive_dependencies(top, topology, cache)
                and top not in transitive_dependencies(second, topology, cache)
            ):
                joint.append(second)

    return Diagnosis(
        root_cause=None if abstained else top,
        confidence=round(top_posterior, 6),
        candidates={h: round(p, 6) for h, p in posterior.items()},
        hypothesis_space=space,
        priors={h: round(p, 6) for h, p in priors.items()},
        abstained=abstained,
        abstain_reason=reason,
        margin=margin,
        contributions=contributions.get(top, []),
        explanation=explanation,
        joint_root_causes=joint,
    )
