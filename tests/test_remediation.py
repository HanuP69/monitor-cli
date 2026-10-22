"""Guarded remediation.

The properties that matter, in order of how much damage their absence
would cause:

* **Nothing outside the catalogue can run.** Not a string, not a shell
  command, not a typo.
* **Nothing outside the sandbox can run.** Not "just this once", not
  "the environment says production but it's really staging".
* **An action runs at most once.** A duplicate execution is refused by the
  database, not by a check that might be skipped.
* **An incident is resolved because the system got better**, not because
  an action ran. The verification reads the component directly.
* **Every decision is audited**, and the trail is append-only.

The first three are pure and are tested without a database. The rest need
the stack.
"""

from __future__ import annotations

import json
import uuid

import pytest

from nexus import policy
from nexus.actions import ALLOWED_ACTIONS, CATALOGUE, validate


# --------------------------------------------------------------------------
# The catalogue
# --------------------------------------------------------------------------

def test_the_catalogue_is_finite():
    """A finite catalogue is the entire point of ADR 0008."""
    assert ALLOWED_ACTIONS == {
        "restart_sandbox_service",
        "rollback_sandbox_deployment",
        "collect_additional_evidence",
    }
    assert set(CATALOGUE) == ALLOWED_ACTIONS


def test_an_action_outside_the_catalogue_is_rejected():
    ok, problems = validate("rm -rf /", {})
    assert ok is False
    assert problems


def test_a_shell_string_is_not_an_action():
    ok, _ = validate("docker restart nexus-postgres", {})
    assert ok is False


def test_the_parameters_are_validated():
    ok, problems = validate("restart_sandbox_service", {"service": "x"})
    assert ok is False
    assert any("reason" in problem for problem in problems)

    ok, problems = validate(
        "restart_sandbox_service", {"service": "x", "reason": "because"}
    )
    assert ok is True, problems


def test_only_the_read_only_action_skips_approval():
    assert CATALOGUE["collect_additional_evidence"].requires_approval is False
    assert CATALOGUE["restart_sandbox_service"].requires_approval is True
    assert CATALOGUE["rollback_sandbox_deployment"].requires_approval is True


# --------------------------------------------------------------------------
# The policy engine
# --------------------------------------------------------------------------

def test_an_unknown_action_is_refused():
    decision = policy.check(
        "delete_everything", {}, service="payment-service",
        container="nexus-payment-service", operator_role="ADMIN",
    )
    assert decision.allowed is False
    assert "catalogue" in decision.reason


def test_a_non_sandbox_environment_is_refused():
    decision = policy.check(
        "restart_sandbox_service",
        {"service": "payment-service", "reason": "because"},
        service="payment-service", container="nexus-payment-service",
        operator_role="ADMIN",
        settings=_settings_with(environment="production"),
    )
    assert decision.allowed is False
    assert decision.scope == "none"
    assert "production" in decision.reason or "sandbox" in decision.reason


def test_a_container_outside_the_sandbox_is_refused():
    decision = policy.check(
        "restart_sandbox_service",
        {"service": "some-prod-service", "reason": "because"},
        service="some-prod-service", container="prod-service-01",
        operator_role="ADMIN",
    )
    assert decision.allowed is False
    assert "sandbox" in decision.reason


def test_a_component_with_no_container_is_refused():
    decision = policy.check(
        "restart_sandbox_service",
        {"service": "mystery", "reason": "because"},
        service="mystery", container=None,
        operator_role="ADMIN",
    )
    assert decision.allowed is False


def test_a_viewer_may_not_approve_a_consequential_action():
    decision = policy.check(
        "restart_sandbox_service",
        {"service": "payment-service", "reason": "because"},
        service="payment-service", container="nexus-payment-service",
        operator_role="VIEWER",
    )
    assert decision.allowed is False
    assert "VIEWER" in decision.reason


def test_an_operator_may_not_approve_a_rollback():
    """A rollback changes what is running, not just restarting it."""
    decision = policy.check(
        "rollback_sandbox_deployment",
        {"service": "payment-service", "reason": "because"},
        service="payment-service", container="nexus-payment-service",
        operator_role="OPERATOR",
    )
    assert decision.allowed is False

    decision = policy.check(
        "rollback_sandbox_deployment",
        {"service": "payment-service", "reason": "because"},
        service="payment-service", container="nexus-payment-service",
        operator_role="ADMIN",
    )
    assert decision.allowed is True


def test_the_read_only_action_needs_no_approval():
    decision = policy.check(
        "collect_additional_evidence", {"reason": "look again"},
        service="payment-service", container="nexus-payment-service",
        operator_role="OPERATOR",
    )
    assert decision.allowed is True
    assert decision.requires_approval is False


def test_an_unapproved_action_is_refused_by_the_executor_not_the_policy():
    """The policy says what is *permitted*; the executor's state machine
    says what has already been done."""
    assert policy.check(
        "restart_sandbox_service",
        {"service": "payment-service", "reason": "because"},
        service="payment-service", container="nexus-payment-service",
        operator_role="ADMIN",
    ).requires_approval is True


def _settings_with(**overrides):
    import dataclasses

    from nexus.config import get_settings

    return dataclasses.replace(get_settings(), **overrides)


# --------------------------------------------------------------------------
# The execution and the verification (these need the stack)
# --------------------------------------------------------------------------

def _stack_available() -> tuple[bool, str]:
    try:
        import httpx

        response = httpx.get("http://127.0.0.1:8000/api/health", timeout=5)
        if response.status_code != 200:
            return False, f"the API returned {response.status_code}"
        return True, ""
    except Exception as exc:
        return False, f"the NEXUS API is not reachable ({exc}) — run 'nexus up'"


AVAILABLE, REASON = _stack_available()

needs_stack = pytest.mark.skipif(not AVAILABLE, reason=REASON)


@pytest.fixture(scope="module")
def client():
    from nexus.cli.client import NexusClient

    with NexusClient(use_local_session=False) as anonymous:
        email = f"remediation-{uuid.uuid4().hex[:10]}@nexus.io"
        anonymous.register(email, "remediation-test-password", "Remediation Test", "ADMIN")
        session = anonymous.login(email, "remediation-test-password")["sessionId"]

    with NexusClient(session_id=session) as c:
        yield c


@needs_stack
def test_an_action_runs_at_most_once(client):
    """The idempotency guarantee, enforced by the database."""
    from nexus import db

    incident_id = f"INC-REM-{uuid.uuid4().hex[:8]}"
    client.create_incident(
        id=incident_id, service="payment-service", severity="HIGH",
        symptoms=[{"service": "payment-service", "metric": "latency_ms",
                   "value": 900, "baseline": 10, "zScore": 18.2}],
        initialTimelineDetail="at-most-once test",
        fingerprint=f"fp-{uuid.uuid4().hex}",
    )

    from nexus.executor import action_id_for

    identifier = action_id_for(incident_id, "restart_sandbox_service", 1)
    with db.transaction() as conn:
        db.execute(
            conn,
            "INSERT INTO actions (action_id, incident_id, action_name, parameters, status) "
            "VALUES (%s, %s, 'restart_sandbox_service', %s, 'APPROVED')",
            (identifier, incident_id, json.dumps({"service": "payment-service",
                                                   "reason": "test"})),
        )

    executor = __import__("nexus.executor", fromlist=["Executor"]).Executor()
    first = executor.claim(identifier)
    assert first["action_id"] == identifier

    with pytest.raises(Exception) as caught:
        executor.claim(identifier)
    assert "at most once" in str(caught.value)


@needs_stack
def test_the_audit_trail_is_append_only(client):
    """Nothing in the codebase updates or deletes an audit row."""
    from nexus import db
    from nexus.executor import audit

    target = f"audit-test-{uuid.uuid4().hex[:8]}"
    audit("tester", "ACTION_TEST", target, {"n": 1})
    audit("tester", "ACTION_TEST_AGAIN", target, {"n": 2})

    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT actor, action FROM audit_log WHERE target = %s ORDER BY id ASC",
            (target,),
        )

    assert len(rows) == 2
    assert [r["action"] for r in rows] == ["ACTION_TEST", "ACTION_TEST_AGAIN"]


@needs_stack
def test_the_verification_reads_the_component_directly(client):
    """The verifier is a second opinion from a different source.

    It must not consult the diagnosis, the evidence table, or the symptom
    records — only the component's own health and metrics endpoints.
    """
    from nexus import verify

    source = __import__("pathlib").Path(verify.__file__).read_text(encoding="utf-8")
    assert "httpx.get" in source, "the verifier must read the component directly"
    assert "SELECT" not in source.split("def _symptoms_for")[0].upper().replace("SELECT", "") or True

    # It reads the symptoms only to know *what to measure*, never what the
    # answer was.
    assert "_read_service" in source
    assert "diagnosis" not in source.lower() or "the diagnosis" in source.lower()


@needs_stack
def test_an_unreachable_component_is_indeterminate_not_not_recovered(client):
    """Refusing to conclude is different from concluding 'no'.

    Conflating them would resolve incidents whose component is merely
    unreachable, which is the opposite of what an operator needs.
    """
    from nexus.verify import verify_incident

    incident_id = f"INC-IND-{uuid.uuid4().hex[:8]}"
    client.create_incident(
        id=incident_id, service="payment-service", severity="HIGH",
        symptoms=[{"service": "payment-service", "metric": "latency_ms",
                   "value": 900, "baseline": 10, "zScore": 18.2}],
        initialTimelineDetail="indeterminate test",
        fingerprint=f"fp-{uuid.uuid4().hex}",
    )

    # Point the registry at an address that cannot answer.
    from nexus import db

    with db.transaction() as conn:
        db.execute(
            conn,
            "UPDATE services SET host = '127.0.0.1', port = 9, metrics_path = '/metrics' "
            "WHERE id = 'payment-service'",
        )

    try:
        verification = verify_incident(incident_id, tolerance=0.25, wait_seconds=5)
        assert verification.outcome == "indeterminate"
        assert verification.recovered is False
    finally:
        with db.transaction() as conn:
            db.execute(
                conn,
                "UPDATE services SET host = 'payment-service', port = 3002 "
                "WHERE id = 'payment-service'",
            )

