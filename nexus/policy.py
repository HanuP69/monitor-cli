"""The policy engine.

ADR 0008: a consequential action requires human approval by default, and
the executor must never run an action outside the sandbox.

This module is where those rules live, and it is deliberately separate from
both the diagnosis (which *proposes*) and the executor (which *performs*).
Three components, one decision each:

    diagnosis  ->  proposes an action from the catalogue
    policy     ->  decides whether it may be performed, and by whom
    executor   ->  performs it, once

Nothing in the diagnosis can widen its own permissions. The policy engine
reads the environment and the service registry; the executor asks the policy
engine and obeys.

## The scope boundary

There is exactly one thing the policy engine will not do, and it is not
negotiable: **act outside the sandbox.**

The sandbox is defined by the environment name and by the container
prefixes that belong to it. A service whose container is not in scope is
refused, and the reason is recorded in the audit trail. Setting
`NEXUS_ENVIRONMENT=production` does not enable more actions — it
**removes** them, because nothing in this codebase has a production
execution path.

## Who may approve

`VIEWER` may not approve anything. `OPERATOR` may approve a service action.
`ADMIN` may additionally approve a deployment rollback, which changes what is
running rather than restarting what is already running.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from .config import get_settings

log = logging.getLogger(__name__)

# The roles that may approve a consequential action, and what each may
# approve.
APPROVER_ROLES = {
    "restart_sandbox_service": {"ADMIN", "OPERATOR"},
    "rollback_sandbox_deployment": {"ADMIN"},
    "collect_additional_evidence": {"ADMIN", "OPERATOR"},
}

# The role an operator must hold to *propose* an action at all.
PROPOSER_ROLES = {"ADMIN", "OPERATOR", "VIEWER"}


@dataclass
class Decision:
    """The outcome of a policy check."""

    allowed: bool
    requires_approval: bool
    reason: str
    scope: str = "sandbox"
    detail: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "requires_approval": self.requires_approval,
            "reason": self.reason,
            "scope": self.scope,
            "detail": self.detail,
        }


def is_sandbox_environment(environment: str | None = None) -> bool:
    """Is this environment one where actions may be performed at all?

    Only the sandbox is. There is no production execution path in this
    codebase, and there is not going to be one added by accident.
    """
    cfg = get_settings()
    name = (environment or cfg.environment or "local").strip().lower()
    return name in cfg.sandbox_environments


def service_in_scope(container: str | None, settings=None) -> bool:
    """Is this container part of the sandbox?"""
    cfg = settings or get_settings()
    if not container:
        return False
    name = container.strip().lower()
    return any(name.startswith(prefix.lower()) for prefix in cfg.sandbox_container_prefixes)


def check(
    action_name: str,
    parameters: dict[str, Any],
    service: str | None = None,
    container: str | None = None,
    operator_role: str | None = None,
    settings=None,
) -> Decision:
    """Decide whether an action may be performed, and by whom.

    The checks run in order of severity, and the first failure is the
    reason — so the reason reported is the *most* important reason it was
    refused, not an arbitrary one.
    """
    cfg = settings or get_settings()

    from .actions import CATALOGUE

    # 1. The action must exist. Nothing outside the catalogue may run.
    spec = CATALOGUE.get(action_name)
    if spec is None:
        return Decision(
            allowed=False,
            requires_approval=True,
            reason=f"'{action_name}' is not in the action catalogue",
            detail={"action_name": action_name},
        )

    # 2. The environment. Nothing runs outside the sandbox.
    if not is_sandbox_environment(cfg.environment):
        return Decision(
            allowed=False,
            requires_approval=True,
            reason=(
                f"the environment is '{cfg.environment}', not a sandbox; "
                "this codebase has no production execution path"
            ),
            scope="none",
            detail={"environment": cfg.environment},
        )

    # 3. The scope. The target container must belong to the sandbox.
    if "service" in spec.params:
        target = parameters.get("service") or service
        if not target:
            return Decision(
                allowed=False, requires_approval=True,
                reason="no target service was given",
            )
        if not service_in_scope(container, cfg):
            return Decision(
                allowed=False,
                requires_approval=True,
                reason=(
                    f"'{target}' is not a sandbox component; the executor may "
                    "only act on components it owns"
                ),
                scope="none",
                detail={"service": target, "container": container},
            )

    # 4. The parameters.
    ok, problems = spec.validate(parameters)
    if not ok:
        return Decision(
            allowed=False,
            requires_approval=True,
            reason="the action parameters are invalid: " + "; ".join(problems),
            detail={"problems": problems},
        )

    # 5. The approver's role.
    requires_approval = spec.requires_approval
    if requires_approval:
        if not operator_role:
            return Decision(
                allowed=False,
                requires_approval=True,
                reason="this action requires an approving operator",
            )
        permitted = APPROVER_ROLES.get(action_name, {"ADMIN"})
        if operator_role not in permitted:
            return Decision(
                allowed=False,
                requires_approval=True,
                reason=(
                    f"the role '{operator_role}' may not approve "
                    f"'{action_name}'; it requires one of {sorted(permitted)}"
                ),
                detail={"role": operator_role, "permitted": sorted(permitted)},
            )

    return Decision(
        allowed=True,
        requires_approval=requires_approval,
        reason=(
            "the action may be performed once an operator has approved it"
            if requires_approval else
            "the action is read-only and may be performed without approval"
        ),
        detail={"action_name": action_name, "role": operator_role},
    )


def can_propose(operator_role: str | None) -> bool:
    return (operator_role or "VIEWER") in PROPOSER_ROLES
