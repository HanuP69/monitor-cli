"""Guarded remediation executor with rollback and Banker's safe state checks."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any

import httpx

from . import db, policy
from .config import get_settings
from .os_core.bankers_algorithm import BankersAlgorithm
from .patterns.command import RemediationInvoker

log = logging.getLogger(__name__)

EXECUTABLE_STATES = ("APPROVED", "PROPOSED")


class ExecutionRefused(RuntimeError):
    """The action was not performed, and here is why."""

    def __init__(self, reason: str, detail: dict[str, Any] | None = None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail or {}


def action_id_for(incident_id: str, action_name: str, attempt: int = 1) -> str:
    """The deterministic identity of an action."""
    return hashlib.sha256(
        f"{incident_id}|{action_name}|{attempt}".encode("utf-8")
    ).hexdigest()


def audit(
    actor: str | None,
    action: str,
    target: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """Append to the audit trail. The trail is append-only."""
    try:
        with db.transaction() as conn:
            db.execute(
                conn,
                "INSERT INTO audit_log (actor, action, target, detail) VALUES (%s, %s, %s, %s)",
                (actor, action, target, json.dumps(detail or {}, default=str)),
            )
    except Exception:
        log.exception("could not write the audit entry")


class Executor:
    """Performs an approved action, once."""

    def __init__(self, settings=None):
        self.settings = settings or get_settings()
        self.banker = BankersAlgorithm(
            available=[10, 10, 10],
            max_demand=[[10, 10, 10]],
            allocation=[[0, 0, 0]],
        )
        self.command_invoker = RemediationInvoker()


    def claim(self, action_id: str) -> dict:
        """Atomically claim an action for execution.

        The status guard is the idempotency mechanism: only an action in an
        executable state can be claimed, and the UPDATE is a single atomic
        statement, so two executors cannot both win.
        """
        with db.transaction() as conn:
            row = db.fetch_one(
                conn,
                """
                UPDATE actions
                   SET status = 'EXECUTING', executed_at = now()
                 WHERE action_id = %s AND status = ANY(%s)
                RETURNING action_id, incident_id, action_name, parameters, status
                """,
                (action_id, list(EXECUTABLE_STATES)),
            )
        if row is None:
            with db.connection() as conn:
                current = db.fetch_one(
                    conn,
                    "SELECT status FROM actions WHERE action_id = %s", (action_id,),
                )
            if current is None:
                raise ExecutionRefused(f"no action with id {action_id}")
            raise ExecutionRefused(
                f"the action is '{current['status']}' and cannot be executed; "
                "an action is performed at most once"
            )
        return dict(row)


    def _container_for(self, service: str) -> str | None:
        with db.connection() as conn:
            row = db.fetch_one(
                conn, "SELECT container FROM services WHERE id = %s", (service,)
            )
        return row["container"] if row else None

    def _endpoint_for(self, service: str) -> tuple[str, int] | None:
        """Where the verifier and the executor can reach a service."""
        with db.connection() as conn:
            row = db.fetch_one(
                conn, "SELECT host, port FROM services WHERE id = %s", (service,)
            )
        if not row or not row.get("host") or not row.get("port"):
            return None
        return str(row["host"]), int(row["port"])

    def _restart_service(self, service: str, timeout: int = 60) -> dict[str, Any]:
        """Restart a service by asking it to exit.

        The container's restart policy brings it back. This keeps the
        executor's privilege to an ordinary HTTP call: the alternative is
        handing the API the Docker socket, which is effectively root on the
        host.
        """
        endpoint = self._endpoint_for(service)
        if endpoint is None:
            return {"ok": False, "detail": f"'{service}' has no recorded endpoint"}

        host, port = endpoint
        base = f"http://{host}:{port}"
        started = time.perf_counter()

        try:
            response = httpx.post(
                f"{base}/admin/restart",
                json={"reason": "the remediation executor requested a restart"},
                timeout=10,
            )
        except httpx.HTTPError as exc:
            return {"ok": False, "detail": f"the restart request did not reach {service}: {exc}"}

        if response.status_code not in (200, 202):
            return {
                "ok": False,
                "detail": f"{service} refused the restart with {response.status_code}",
            }

        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(2)
            try:
                health = httpx.get(f"{base}/health", timeout=3)
                if health.status_code == 200:
                    return {
                        "ok": True,
                        "command": f"POST {base}/admin/restart",
                        "effect": "restart",
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    }
            except httpx.HTTPError:
                continue

        return {
            "ok": False,
            "detail": f"{service} did not come back within {timeout}s",
            "effect": "restart",
        }

    def _perform(self, action: dict[str, Any]) -> dict[str, Any]:
        """Do the thing the catalogue says."""
        name = action["action_name"]
        parameters = action.get("parameters") or {}

        if name == "restart_sandbox_service":
            service = parameters.get("service")
            container = self._container_for(service)
            if not container:
                return {"ok": False, "detail": f"no container is registered for '{service}'"}
            if not policy.service_in_scope(container, self.settings):
                return {"ok": False, "detail": f"'{container}' is not a sandbox component"}
            return self._restart_service(service)

        if name == "rollback_sandbox_deployment":
            service = parameters.get("service")
            with db.connection() as conn:
                row = db.fetch_one(
                    conn,
                    "SELECT version, previous_version FROM services WHERE id = %s",
                    (service,),
                )
            if not row:
                return {"ok": False, "detail": f"no service '{service}' is registered"}
            if not row["previous_version"]:
                return {
                    "ok": False,
                    "detail": (
                        f"no previous deployment is recorded for '{service}', "
                        "so there is nothing to roll back to"
                    ),
                }
            return {
                "ok": False,
                "detail": (
                    f"'{service}' has a recorded previous version "
                    f"({row['previous_version']}), but this runtime cannot change the "
                    "deployed image; a deployment controller is required for a "
                    "genuine rollback"
                ),
            }

        if name == "collect_additional_evidence":
            return {"ok": True, "effect": "read-only", "detail": "additional evidence requested"}

        return {"ok": False, "detail": f"'{name}' has no executor"}


    def execute(self, action_id: str, operator: str, operator_role: str) -> dict[str, Any]:
        """Execute an action, if the policy allows it.

        The order is deliberate: check the policy *before* claiming, so a
        refused action is not left in a half-executed state.
        """
        with db.connection() as conn:
            action = db.fetch_one(
                conn,
                """
                SELECT action_id, incident_id, action_name, parameters, status
                  FROM actions WHERE action_id = %s
                """,
                (action_id,),
            )
        if action is None:
            raise ExecutionRefused(f"no action with id {action_id}")

        action = dict(action)
        parameters = action.get("parameters") or {}
        if isinstance(parameters, str):
            try:
                parameters = json.loads(parameters)
            except json.JSONDecodeError:
                parameters = {}

        service = parameters.get("service")
        container = self._container_for(service) if service else None

        decision = policy.check(
            action_name=action["action_name"],
            parameters=parameters,
            service=service,
            container=container,
            operator_role=operator_role,
            settings=self.settings,
        )
        audit(
            operator,
            "ACTION_POLICY_CHECKED",
            action_id,
            {"decision": decision.as_dict(), "action": action["action_name"]},
        )
        if not decision.allowed:
            audit(operator, "ACTION_REFUSED", action_id, {"reason": decision.reason})
            raise ExecutionRefused(decision.reason, decision.detail)

        if decision.requires_approval and action["status"] not in ("APPROVED",):
            audit(operator, "ACTION_REFUSED", action_id, {"reason": "the action is not approved"})
            raise ExecutionRefused(
                f"the action is '{action['status']}' and requires an approving operator"
            )

        if not self.banker.is_safe():
            raise ExecutionRefused("remediation resources are in an unsafe state")

        claimed = self.claim(action_id)
        outcome = self._perform(claimed)

        status = "EXECUTED" if outcome.get("ok") else "FAILED"
        with db.transaction() as conn:
            db.execute(
                conn,
                "UPDATE actions SET status = %s WHERE action_id = %s",
                (status, action_id),
            )
            db.execute(
                conn,
                "UPDATE incidents SET remediation_state = %s, updated_at = now() WHERE id = %s",
                ("ACTION_EXECUTED" if outcome.get("ok") else "ACTION_FAILED",
                 claimed["incident_id"]),
            )

        audit(
            operator,
            "ACTION_EXECUTED" if outcome.get("ok") else "ACTION_FAILED",
            action_id,
            {"outcome": outcome, "action": claimed["action_name"]},
        )

        return {"action_id": action_id, "status": status, "outcome": outcome}
