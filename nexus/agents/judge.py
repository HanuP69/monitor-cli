"""The LLM Judge.

The Judge does not decide. It *scores* a hypothesis space it did not
create, and it must justify every score with an evidence group. Its
output is fused with the mathematical posterior in log space (see
`nexus_core.fusion`), and the math's abstention rules are re-applied
afterwards.

## Anti-hallucination contract

1. The Judge sees structured evidence summaries, never raw labels.
2. Its output must be a JSON object with a `scores` mapping whose keys are
   *exactly* the candidates the math produced. Extra or missing keys are
   rejected.
3. The scores must sum to 1.0 (tolerance 1e-3).
4. A `counter_hypothesis` field is allowed, but it names a component the
   Judge thinks is missing; the supervisor verifies it against the evidence
   before it can influence anything.
5. Low confidence is reported as `abstain: true`, which the supervisor
   treats as "the LLM declined to score".

If any of these fail, the Judge returns `valid=False` and the supervisor
falls back to math-only. A malformed LLM response can never poison the
decision.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from ..llm.provider import LLMProvider

__all__ = ["JudgeVerdict", "judge", "build_prompt", "parse_response"]


JUDGE_SYSTEM = (
    "You are an SRE root-cause analyst. You score the plausibility of "
    "candidate root causes given structured evidence. You never invent "
    "candidates: you score exactly the set you are given. You cite the "
    "evidence group that supports each score. If the evidence is "
    "insufficient, you abstain. Output ONLY a single JSON object."
)


@dataclass
class JudgeVerdict:
    valid: bool
    candidates: dict[str, float] = field(default_factory=dict)
    abstained: bool = False
    abstain_reason: str | None = None
    counter_hypothesis: str | None = None
    rationale: str = ""
    raw: str = ""
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "candidates": self.candidates,
            "abstained": self.abstained,
            "abstainReason": self.abstain_reason,
            "counterHypothesis": self.counter_hypothesis,
            "rationale": self.rationale,
            "error": self.error,
        }


def _summarise_evidence(evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A compact, structured view of the evidence for the prompt."""
    out = []
    for item in evidence or []:
        payload = item.get("payload") or {}
        out.append({
            "component": item.get("component") or payload.get("service"),
            "kind": item.get("kind"),
            "metric": payload.get("metric"),
            "magnitude": item.get("observed_value"),
            "baseline": item.get("baseline_value"),
            "z": item.get("zScore") if "zScore" in item else payload.get("zScore"),
            "source": item.get("source"),
        })
    return out


def build_prompt(
    *,
    service: str,
    candidates: list[str],
    math_candidates: dict[str, float],
    evidence: list[dict[str, Any]],
    topology: dict[str, list[str]] | None = None,
    signature_metrics: list[str] | None = None,
) -> str:
    payload = {
        "incident_service": service,
        "candidates": candidates,
        "math_posterior": {k: round(v, 4) for k, v in (math_candidates or {}).items()},
        "evidence": _summarise_evidence(evidence),
        "topology": topology or {},
        "signature_metrics": signature_metrics or [],
        "instructions": (
            "Score each candidate's plausibility as the root cause, from 0 to 1. "
            "Keys of `scores` must be EXACTLY the candidates list. Scores must "
            "sum to 1.0. Cite the evidence group supporting each score in "
            "`rationale`. If the evidence does not support a decision, set "
            "`abstain` to true and still provide a best-effort distribution. "
            "You may propose one `counter_hypothesis` (a component you think is "
            "missing from the candidate set) but you cannot score it. "
            "Return JSON only: {\"scores\": {...}, \"abstain\": bool, "
            "\"abstain_reason\": str|null, \"counter_hypothesis\": str|null, "
            "\"rationale\": str}."
        ),
    }
    return json.dumps(payload, indent=2, default=str)


def parse_response(
    raw: str,
    candidates: list[str],
) -> JudgeVerdict:
    """Parse and validate an LLM response. Never raises."""
    candidate_set = set(candidates)
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        # Try to find a JSON object inside the text.
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                data = json.loads(raw[start : end + 1])
            except json.JSONDecodeError:
                return JudgeVerdict(valid=False, raw=raw, error=f"json parse error: {exc}")
        else:
            return JudgeVerdict(valid=False, raw=raw, error=f"json parse error: {exc}")

    if not isinstance(data, dict):
        return JudgeVerdict(valid=False, raw=raw, error="response is not a JSON object")

    scores = data.get("scores")
    if not isinstance(scores, dict):
        return JudgeVerdict(valid=False, raw=raw, error="missing or invalid `scores`")

    # Keys must match exactly.
    if set(scores.keys()) != candidate_set:
        return JudgeVerdict(
            valid=False, raw=raw,
            error=f"score keys {sorted(scores.keys())} != candidates {sorted(candidate_set)}",
        )

    try:
        parsed = {k: float(v) for k, v in scores.items()}
    except (TypeError, ValueError) as exc:
        return JudgeVerdict(valid=False, raw=raw, error=f"non-numeric score: {exc}")

    if any(not math.isfinite(v) or v < 0 for v in parsed.values()):
        return JudgeVerdict(valid=False, raw=raw, error="scores must be finite and non-negative")

    total = sum(parsed.values())
    if total <= 0 or abs(total - 1.0) > 1e-3:
        return JudgeVerdict(valid=False, raw=raw, error=f"scores sum to {total}, expected 1.0")

    # Normalise to exactly 1.0.
    parsed = {k: v / total for k, v in parsed.items()}

    abstained = bool(data.get("abstain", False))
    abstain_reason = data.get("abstain_reason")
    if abstained and not abstain_reason:
        abstain_reason = "the judge declined to score"

    counter = data.get("counter_hypothesis")
    if counter is not None and not isinstance(counter, str):
        counter = None

    rationale = data.get("rationale")
    if not isinstance(rationale, str):
        rationale = ""

    return JudgeVerdict(
        valid=True,
        candidates=parsed,
        abstained=abstained,
        abstain_reason=abstain_reason,
        counter_hypothesis=counter,
        rationale=rationale,
        raw=raw,
    )


def judge(
    *,
    service: str,
    candidates: list[str],
    math_candidates: dict[str, float],
    evidence: list[dict[str, Any]],
    topology: dict[str, list[str]] | None = None,
    signature_metrics: list[str] | None = None,
    provider: LLMProvider | None = None,
) -> JudgeVerdict:
    """Run the Judge against the given hypothesis space.

    Returns a `JudgeVerdict`. On any failure (bad JSON, wrong keys, network
    error) it returns `valid=False` with the reason, and the supervisor
    falls back to math-only.
    """
    if provider is None:
        from ..llm.provider import get_default_llm_provider

        provider = get_default_llm_provider()

    prompt = build_prompt(
        service=service,
        candidates=candidates,
        math_candidates=math_candidates,
        evidence=evidence,
        topology=topology,
        signature_metrics=signature_metrics,
    )

    try:
        raw = provider.complete(prompt, system=JUDGE_SYSTEM, temperature=0.0)
    except Exception as exc:  # pragma: no cover - network
        return JudgeVerdict(valid=False, raw="", error=f"provider error: {exc}")

    return parse_response(raw, candidates)