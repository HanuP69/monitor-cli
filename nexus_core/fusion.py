"""Fusion of the mathematical posterior with the LLM Judge's posterior.

The diagnosis decision is never an LLM vote. It is a *fusion* of two
independent evidence streams, computed in log space, with abstention
re-applied afterwards. The LLM can only sharpen a conclusion the math
already supports, or force an abstention when the two disagree; it can
never silently flip an answer.

## The model

    log P_final(H)  =  alpha * log P_math(H)
                    +  beta  * log P_llm(H)
                    +  log Prior_learned(H)

with alpha + beta = 1. The result is normalised over the hypothesis space
and abstention is re-applied with the same margin/floor as the engine.

## Disagreement

When the math and the Judge disagree beyond a threshold, the fusion does
not pick a side. It reports `disagreement=True` and the supervisor
routes to the Critic, which either gathers more evidence or abstains.

This module is pure: no database, no Redis, no HTTP, no LLM. It takes
two candidate dicts and returns a fused verdict. That is what makes it
testable and what makes the fusion auditable.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable

__all__ = [
    "FusedVerdict",
    "fuse",
    "disagreement",
    "DEFAULT_ALPHA",
    "DEFAULT_BETA",
    "DISAGREEMENT_DELTA",
]

DEFAULT_ALPHA = 0.70
DEFAULT_BETA = 0.30

# |P_math_top - P_llm_top| above this is a disagreement.
DISAGREEMENT_DELTA = 0.35

# Abstention thresholds, kept in sync with engine.py.
ABSTAIN_MARGIN = 0.20
ABSTAIN_FLOOR = 0.35


@dataclass
class FusedVerdict:
    """The result of fusing two posteriors."""

    root_cause: str | None
    confidence: float | None
    candidates: dict[str, float] = field(default_factory=dict)
    margin: float | None = None
    abstained: bool = False
    abstain_reason: str | None = None
    disagreement: bool = False
    math_top: str | None = None
    llm_top: str | None = None
    math_top_posterior: float | None = None
    llm_top_posterior: float | None = None
    alpha: float = DEFAULT_ALPHA
    beta: float = DEFAULT_BETA

    def as_dict(self) -> dict[str, Any]:
        return {
            "rootCause": self.root_cause,
            "confidence": self.confidence,
            "candidates": self.candidates,
            "margin": self.margin,
            "abstained": self.abstained,
            "abstainReason": self.abstain_reason,
            "disagreement": self.disagreement,
            "mathTop": self.math_top,
            "llmTop": self.llm_top,
            "mathTopPosterior": self.math_top_posterior,
            "llmTopPosterior": self.llm_top_posterior,
            "alpha": self.alpha,
            "beta": self.beta,
        }


def _top(candidates: dict[str, float] | None) -> tuple[str | None, float]:
    if not candidates:
        return None, 0.0
    ordered = sorted(candidates.items(), key=lambda kv: kv[1], reverse=True)
    return ordered[0][0], float(ordered[0][1])


def disagreement(
    math_candidates: dict[str, float],
    llm_candidates: dict[str, float],
    *,
    delta: float = DISAGREEMENT_DELTA,
) -> bool:
    """Do the two streams disagree enough to require a Critic pass?"""
    math_top, math_p = _top(math_candidates)
    llm_top, llm_p = _top(llm_candidates)
    if math_top is None or llm_top is None:
        return False
    if math_top != llm_top:
        return True
    return abs(math_p - llm_p) > delta


def fuse(
    math_candidates: dict[str, float],
    llm_candidates: dict[str, float] | None = None,
    *,
    alpha: float = DEFAULT_ALPHA,
    beta: float | None = None,
    prior_overrides: dict[str, float] | None = None,
    abstain_margin: float = ABSTAIN_MARGIN,
    abstain_floor: float = ABSTAIN_FLOOR,
    hypothesis_space: Iterable[str] | None = None,
) -> FusedVerdict:
    """Fuse two posteriors in log space.

    `math_candidates` and `llm_candidates` are `{component: posterior}` dicts.
    The hypothesis space is the union of their keys (or `hypothesis_space`
    if given). Missing candidates are treated as zero.

    `prior_overrides`, when given, multiplies the fused posterior (used for
    the learned per-tenant prior). When it is `None`, priors are uniform.
    """
    if beta is None:
        beta = 1.0 - alpha

    space = list(hypothesis_space) if hypothesis_space is not None else sorted(
        set(math_candidates or {}) | set(llm_candidates or {})
    )
    if not space:
        return FusedVerdict(
            root_cause=None, confidence=None, abstained=True,
            abstain_reason="no hypothesis space to fuse over",
            alpha=alpha, beta=beta,
        )

    llm = llm_candidates or {}

    # Learned prior (uniform by default — the honest choice).
    overrides = prior_overrides or {}
    raw_priors = {h: overrides.get(h, 1.0) for h in space}
    prior_total = sum(raw_priors.values()) or len(space)
    priors = {h: raw_priors[h] / prior_total for h in space}

    log_posteriors: dict[str, float] = {}
    for hypothesis in space:
        p_math = float((math_candidates or {}).get(hypothesis, 0.0))
        p_llm = float(llm.get(hypothesis, 0.0))
        # Clamp to avoid log(0).
        p_math = max(p_math, 1e-12)
        p_llm = max(p_llm, 1e-12)
        log_p = alpha * math.log(p_math) + beta * math.log(p_llm) + math.log(priors[hypothesis])
        log_posteriors[hypothesis] = log_p

    peak = max(log_posteriors.values())
    exponentials = {h: math.exp(v - peak) for h, v in log_posteriors.items()}
    denominator = sum(exponentials.values()) or 1.0
    posterior = {h: exponentials[h] / denominator for h in space}

    ordered = sorted(posterior.items(), key=lambda kv: kv[1], reverse=True)
    top, top_posterior = ordered[0]
    margin = round(top_posterior - ordered[1][1], 6) if len(ordered) > 1 else None

    math_top, math_p = _top(math_candidates or {})
    llm_top, llm_p = _top(llm)

    disagree = disagreement(math_candidates or {}, llm)

    # Abstention.
    abstained = False
    reason = None
    if top_posterior < abstain_floor:
        abstained = True
        reason = (
            f"the fused posterior is only {top_posterior:.1%} confident, "
            f"below the {abstain_floor:.0%} floor"
        )
    elif margin is not None and margin < abstain_margin:
        abstained = True
        reason = (
            f"the evidence does not separate the top two hypotheses "
            f"(margin {margin:.3f}, below {abstain_margin:.2f})"
        )

    # A disagreement is reported but does not by itself abstain — the
    # supervisor decides whether to gather more evidence or abstain. The
    # verdict carries the flag so the caller can route.
    root_cause = None if abstained else top

    return FusedVerdict(
        root_cause=root_cause,
        confidence=round(top_posterior, 6),
        candidates={h: round(p, 6) for h, p in posterior.items()},
        margin=margin,
        abstained=abstained,
        abstain_reason=reason,
        disagreement=disagree,
        math_top=math_top,
        llm_top=llm_top,
        math_top_posterior=round(math_p, 6) if math_candidates else None,
        llm_top_posterior=round(llm_p, 6) if llm else None,
        alpha=alpha,
        beta=beta,
    )
