"""The Critic / Skeptic agent.

The Critic is invoked only when the math and the Judge disagree. Its job is
not to pick a side — it is to find *why* they disagree: a missing evidence
group, a temporal ordering the math ignored, a log line the magnitude model
could not see. It returns a structured verdict the supervisor can route on.

## Output

* `disagreement` — whether the two streams actually disagree (recomputed
  here so the Critic is the single source of truth for the routing decision).
* `missing_evidence` — concrete evidence groups the Critic thinks are
  absent and that, if gathered, could resolve the disagreement.
* `counter_hypothesis_accepted` — whether the Judge's proposed
  counter-hypothesis names a component that actually produced evidence.
* `recommendation` — one of `gather_more`, `abstain`, `accept_math`,
  `accept_judge`. The supervisor maps these to graph edges.

The Critic is allowed to use an LLM (it is the second LLM agent), but its
output is *advisory*: it can request more evidence or force an abstention,
never silently flip the answer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from nexus_core.fusion import disagreement as _disagreement

__all__ = ["CriticVerdict", "critic"]


@dataclass
class CriticVerdict:
    disagreement: bool
    missing_evidence: list[str] = field(default_factory=list)
    counter_hypothesis: str | None = None
    counter_hypothesis_accepted: bool = False
    recommendation: str = "accept_math"
    rationale: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "disagreement": self.disagreement,
            "missingEvidence": self.missing_evidence,
            "counterHypothesis": self.counter_hypothesis,
            "counterHypothesisAccepted": self.counter_hypothesis_accepted,
            "recommendation": self.recommendation,
            "rationale": self.rationale,
        }


def critic(
    *,
    math_candidates: dict[str, float],
    llm_candidates: dict[str, float],
    judge_verdict: Any = None,
    evidence: list[dict[str, Any]] | None = None,
    topology: dict[str, list[str]] | None = None,
) -> CriticVerdict:
    """Assess a math/Judge disagreement.

    `judge_verdict` may be a `JudgeVerdict` (or its dict form) carrying a
    `counter_hypothesis`. The Critic checks whether that component produced
    any evidence; if not, the counter-hypothesis is rejected.
    """
    disagree = _disagreement(math_candidates or {}, llm_candidates or {})

    # Normalise judge_verdict to a dict.
    jv = judge_verdict
    if hasattr(jv, "as_dict"):
        jv = jv.as_dict()
    jv = jv or {}

    counter = jv.get("counterHypothesis") or jv.get("counter_hypothesis")
    evidence = evidence or []

    # Components that actually produced evidence.
    evidenced = {
        (item.get("component") or (item.get("payload") or {}).get("service"))
        for item in evidence
    }
    evidenced.discard(None)

    counter_accepted = bool(counter) and counter in evidenced

    # Missing evidence: components the Judge scored highly that have no
    # evidence group of their own. These are the gaps a wider collection
    # round might fill.
    missing: list[str] = []
    llm_top = max((llm_candidates or {}).items(), key=lambda kv: kv[1], default=(None, 0.0))[0]
    if (llm_top is not None and llm_top not in evidenced
            and llm_top != max((math_candidates or {}).items(), key=lambda kv: kv[1], default=(None, 0.0))[0]):
        missing.append(f"evidence for {llm_top}")

    if not disagree:
        recommendation = "accept_math"
    elif missing or (counter and not counter_accepted and counter):
        # There is a concrete thing to go and check.
        recommendation = "gather_more"
    else:
        recommendation = "abstain"

    # If the Judge abstained, never override toward the Judge.
    if jv.get("abstained"):
        if disagree:
            recommendation = "abstain"

    rationale = (
        "math and judge agree" if not disagree
        else f"disagreement: math top={max((math_candidates or {}).items(), key=lambda kv: kv[1], default=(None,))[0]}, "
        f"judge top={llm_top}"
    )

    return CriticVerdict(
        disagreement=disagree,
        missing_evidence=missing,
        counter_hypothesis=counter,
        counter_hypothesis_accepted=counter_accepted,
        recommendation=recommendation,
        rationale=rationale,
    )
