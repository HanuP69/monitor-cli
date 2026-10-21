"""The rule-based baseline.

The comparison in `docs/plan.md` requires "a simple rule-based baseline".
This is it: the rule an on-call engineer would apply, written down.

    *Find the component with the worst symptom. If it has a dependency that
    is also symptomatic, the dependency is the cause — the component is
    reporting someone else's failure. Otherwise the component itself is.*

It uses the topology, but only **one hop**. That is the honest difference
between it and the probabilistic engine, which reasons over the transitive
closure, models the evidence explicitly, and can abstain.

Its confidence is a fixed 0.8 — the number a human would write down. That
matters for calibration: a baseline with an uncalibrated fixed confidence
cannot be calibrated away, and the comparison shows it.

Nothing here is a strawman. The baseline is a fair statement of the
simplest defensible rule, and the engine has to beat it on accuracy *and*
on the quality of its uncertainty.
"""

from __future__ import annotations

from typing import Any, Sequence

from .engine import Evidence, transitive_dependencies

__all__ = ["rule_based_diagnose", "BASELINE_CONFIDENCE"]

# The confidence a human would assert. Deliberately not 1.0, and
# deliberately not calibrated.
BASELINE_CONFIDENCE = 0.8


def _severity(item: Evidence) -> float:
    """How bad does this observation look?

    Uses the z-score when there is one, and falls back to the relative
    deviation from the baseline. A rule, not a model.
    """
    if item.z is not None:
        return abs(float(item.z))
    if item.observed_value is not None and item.baseline_value:
        try:
            baseline = float(item.baseline_value)
        except (TypeError, ValueError):
            return 0.0
        if baseline == 0:
            return 0.0
        return abs((float(item.observed_value) - baseline) / baseline)
    return 1.0


def rule_based_diagnose(
    service: str,
    evidence: Sequence[Evidence],
    topology: dict[str, list[str]],
) -> dict[str, Any]:
    """The baseline's answer."""
    if not evidence:
        return {
            "rootCause": None,
            "confidence": 0.0,
            "candidates": {},
            "method": "rule_based_one_hop",
            "abstained": True,
            "abstainReason": "no evidence",
        }

    # Group by component and take the worst observation in each.
    worst: dict[str, float] = {}
    for item in evidence:
        component = item.component
        worst[component] = max(worst.get(component, 0.0), _severity(item))

    if not worst:
        return {
            "rootCause": None,
            "confidence": 0.0,
            "candidates": {},
            "method": "rule_based_one_hop",
            "abstained": True,
            "abstainReason": "no evidence",
        }

    # The component with the worst symptom is the prime suspect.
    suspect = max(worst.items(), key=lambda kv: kv[1])[0]

    # Rule: if the suspect has a symptomatic dependency, that dependency is
    # the cause — the suspect is reporting someone else's failure.
    # ONE hop only: this is what makes it a baseline.
    cause = suspect
    for dependency in topology.get(suspect, []):
        if dependency in worst:
            cause = dependency
            break

    candidates = {cause: BASELINE_CONFIDENCE}
    for component, severity in worst.items():
        if component != cause:
            candidates[component] = round(BASELINE_CONFIDENCE * 0.5, 6)

    total = sum(candidates.values()) or 1.0
    normalised = {k: round(v / total, 6) for k, v in candidates.items()}

    return {
        "rootCause": cause,
        "confidence": BASELINE_CONFIDENCE,
        "candidates": normalised,
        "method": "rule_based_one_hop",
        "abstained": False,
        "abstainReason": None,
        "explanation": (
            f"{suspect} had the worst symptom"
            + (f", and its dependency {cause} was also symptomatic" if cause != suspect else "")
        ),
    }
