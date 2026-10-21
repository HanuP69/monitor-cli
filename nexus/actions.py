"""The action catalogue.

ADR 0008: the diagnosis engine may only propose an action from a finite,
typed catalogue. Nothing executes a string. This module is that catalogue.

Phase 4 adds the catalogue and the *proposal* path. Phase 6 adds the
executor, the approval gate and the independent verification. The split is
deliberate: the proposal path is what lets the workflow branch on "is this
action safe to propose?", and it can be tested without an executor that
can do damage.

## Why a catalogue and not a string

The baseline engine produced strings like `docker restart nexus-redis` and
the policy engine decided whether to run them based on a softmax output
that was not a probability. Both halves of that are wrong:

* an unbounded action space is an injection surface, however carefully the
  string is built;
* an uncalibrated statistic is not an authorisation criterion.

A finite catalogue with typed parameters, validated in one place, closes
both.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# The catalogue. Nothing outside this set can ever be proposed.
ALLOWED_ACTIONS = {
    "restart_sandbox_service",
    "rollback_sandbox_deployment",
    "collect_additional_evidence",
}


@dataclass(frozen=True)
class ActionSpec:
    """One entry in the catalogue."""

    name: str
    description: str
    # The parameters this action accepts, with their types and bounds.
    params: dict[str, str] = field(default_factory=dict)
    # Whether the action is safe to reverse.
    reversibility: str = "reversible"
    # Whether a human must approve before it runs. Consequential actions do.
    requires_approval: bool = True
    # The bounded set of side effects it may have.
    effect: str = ""

    def validate(self, parameters: dict[str, Any]) -> tuple[bool, list[str]]:
        """Check the parameters against the specification."""
        problems: list[str] = []

        unknown = set(parameters) - set(self.params)
        for name in sorted(unknown):
            problems.append(f"unknown parameter '{name}'")

        missing = set(self.params) - set(parameters)
        for name in sorted(missing):
            problems.append(f"missing required parameter '{name}'")

        for name, spec in self.params.items():
            if name not in parameters:
                continue
            value = parameters[name]
            if spec == "service":
                if not isinstance(value, str) or not value.strip():
                    problems.append(f"parameter '{name}' must be a non-empty string")
            elif spec == "attempt":
                if not isinstance(value, int) or value < 1:
                    problems.append(f"parameter '{name}' must be a positive integer")
            elif spec == "reason":
                if not isinstance(value, str) or not value.strip():
                    problems.append(f"parameter '{name}' must be a non-empty string")

        return (not problems), problems


CATALOGUE: dict[str, ActionSpec] = {
    "restart_sandbox_service": ActionSpec(
        name="restart_sandbox_service",
        description="Restart a service container in the sandbox environment.",
        params={"service": "service", "reason": "reason"},
        reversibility="reversible",
        requires_approval=True,
        effect="the target container is restarted; in-flight requests to it fail",
    ),
    "rollback_sandbox_deployment": ActionSpec(
        name="rollback_sandbox_deployment",
        description="Roll a sandbox deployment back to its previous version.",
        params={"service": "service", "reason": "reason"},
        reversibility="compensatable",
        requires_approval=True,
        effect="the deployment is rolled back; the previous version is restored",
    ),
    "collect_additional_evidence": ActionSpec(
        name="collect_additional_evidence",
        description="Gather more evidence before deciding anything.",
        params={"reason": "reason"},
        reversibility="reversible",
        requires_approval=False,
        effect="read-only: telemetry is collected and stored",
    ),
}


def get(name: str) -> ActionSpec | None:
    return CATALOGUE.get(name)


def is_allowed(name: str) -> bool:
    return name in ALLOWED_ACTIONS


def validate(name: str, parameters: dict[str, Any]) -> tuple[bool, list[str]]:
    """Validate a proposed action and its parameters."""
    spec = CATALOGUE.get(name)
    if spec is None:
        return False, [f"'{name}' is not in the action catalogue"]
    return spec.validate(parameters)


# --------------------------------------------------------------------------
# Proposal
# --------------------------------------------------------------------------

# Which action the diagnosis suggests for a given cause. Deliberately
# conservative: when in doubt, gather more evidence rather than act.
CAUSE_ACTIONS = {
    "memory_leak": ("restart_sandbox_service", "the container was likely OOM-killed"),
    "payment-service": ("restart_sandbox_service", "the service reported a process failure"),
    "redis": ("restart_sandbox_service", "the dependency reported an availability failure"),
    "postgres": ("restart_sandbox_service", "the dependency reported an availability failure"),
    "mongodb": ("restart_sandbox_service", "the dependency reported an availability failure"),
    "traffic": ("collect_additional_evidence", "a traffic anomaly needs more context"),
}


def propose(root_cause: str | None, service: str, reason: str) -> dict[str, Any] | None:
    """Propose a typed action for a diagnosed cause.

    Returns None when no action is appropriate — which is a legitimate
    outcome, and better than inventing one.
    """
    if not root_cause:
        return None

    name, default_reason = CAUSE_ACTIONS.get(
        root_cause, ("collect_additional_evidence", "the cause is not specific enough to act on")
    )
    spec = CATALOGUE.get(name)
    if spec is None:
        return None

    parameters: dict[str, Any] = {"reason": reason or default_reason}
    if "service" in spec.params:
        parameters["service"] = service

    ok, problems = spec.validate(parameters)
    if not ok:
        return None

    return {
        "action_name": name,
        "parameters": parameters,
        "requires_approval": spec.requires_approval,
        "reversibility": spec.reversibility,
        "description": spec.description,
        "effect": spec.effect,
    }
