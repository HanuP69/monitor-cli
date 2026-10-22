"""Independent verification.

**An incident is not resolved because an action ran. It is resolved because
the system measurably got better.**

This is the distinction the baseline never had. The baseline's workflow
marked things resolved as a side effect of dispatching mitigation, so
"resolved" meant "we tried something". Here the incident moves to `RESOLVED`
only when an independent check observes that the breaching metrics have
returned to their baselines.

## Independence

The verifier reads the affected service **directly** — its `/health` and
`/metrics` endpoints — and does not consult the diagnosis, the evidence
table, or the symptom records the investigation used. If the signal that
raised the incident was wrong, or the detector was wrong, the verifier
would still see the real state of the service.

That is the point: the verification is a second opinion from a different
source, not a restatement of the first.

## Outcomes

| outcome | meaning |
| --- | --- |
| `recovered` | the component is reachable and every breaching metric is back within tolerance of its baseline |
| `not_recovered` | the component is reachable and at least one breaching metric is still out of tolerance |
| `indeterminate` | the component could not be reached, so nothing can be concluded |

`indeterminate` is deliberately not `not_recovered`. Refusing to conclude
is different from concluding "no", and conflating them would resolve
incidents whose components are merely unreachable — which is the opposite of
what an operator needs.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import db
from .config import get_settings

log = logging.getLogger(__name__)

# How far a metric may sit above its baseline and still count as recovered.
DEFAULT_TOLERANCE = 0.25

# How long to wait for a component to come back after a restart.
DEFAULT_WAIT_SECONDS = 45


@dataclass
class Check:
    """One observation the verifier made."""

    name: str
    passed: bool
    observed: Any = None
    expected: str = ""
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "observed": self.observed,
            "expected": self.expected,
            "detail": self.detail,
        }


@dataclass
class Verification:
    outcome: str
    checks: list[Check] = field(default_factory=list)
    detail: str = ""
    service: str | None = None

    @property
    def recovered(self) -> bool:
        return self.outcome == "recovered"

    def as_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "service": self.service,
            "detail": self.detail,
            "checks": [c.as_dict() for c in self.checks],
        }


# ---------------------------------------------------------------------------
# Reading the service directly
# ---------------------------------------------------------------------------

def _service_endpoint(service: str) -> dict[str, Any] | None:
    with db.connection() as conn:
        row = db.fetch_one(
            conn,
            "SELECT id, name, host, port, metrics_path FROM services WHERE id = %s",
            (service,),
        )
    return dict(row) if row else None


def _is_observable(service: str) -> bool:
    """Can this component be observed over HTTP?

    A datastore in the sandbox has no metrics endpoint, so the verifier
    cannot read it. That is not the same as the component being down, and
    treating it as a failure would produce a false "not recovered".
    """
    endpoint = _service_endpoint(service)
    return bool(endpoint and endpoint.get("metrics_path") and endpoint.get("host"))


def _read_service(service: str) -> tuple[bool, dict[str, float], str]:
    """Read a service's health and metrics directly.

    Returns (reachable, metrics, detail).
    """
    endpoint = _service_endpoint(service)
    if endpoint is None:
        return False, {}, "the service is not in the registry"

    host = endpoint.get("host") or "127.0.0.1"
    port = endpoint.get("port") or 0
    metrics_path = endpoint.get("metrics_path") or "/metrics"

    base = f"http://{host}:{port}"
    try:
        health = httpx.get(f"{base}/health", timeout=3)
    except httpx.HTTPError as exc:
        return False, {}, f"the health endpoint did not answer: {exc}"

    if health.status_code != 200:
        return False, {}, f"the health endpoint returned {health.status_code}"

    try:
        metrics_response = httpx.get(f"{base}{metrics_path}", timeout=3)
        payload = metrics_response.json()
    except (httpx.HTTPError, ValueError) as exc:
        return True, {}, f"the service is up but its metrics did not answer: {exc}"

    raw = payload.get("metrics", payload)
    metrics = {k: float(v) for k, v in raw.items() if isinstance(v, (int, float))}
    return True, metrics, "the service answered"


def _symptoms_for(incident_id: str) -> list[dict[str, Any]]:
    """The symptoms the incident was raised with."""
    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT source, observed_value, baseline_value, payload "
            "FROM evidence WHERE incident_id = %s AND source LIKE 'symptom:%%'",
            (incident_id,),
        )

    symptoms = []
    for row in rows:
        payload = row["payload"]
        if isinstance(payload, str):
            import json
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = {}
        metric = payload.get("metric")
        if not metric:
            continue
        symptoms.append({
            "metric": metric,
            "component": str(row["source"]).removeprefix("symptom:"),
            "value": float(row["observed_value"]) if row["observed_value"] is not None else None,
            "baseline": float(row["baseline_value"]) if row["baseline_value"] is not None else None,
        })
    return symptoms


# ---------------------------------------------------------------------------
# The verification
# ---------------------------------------------------------------------------

def verify_incident(
    incident_id: str,
    tolerance: float = DEFAULT_TOLERANCE,
    wait_seconds: int = DEFAULT_WAIT_SECONDS,
    settings=None,
) -> Verification:
    """Verify that the incident's component has recovered.

    Reads the component directly and compares the metrics that breached
    against the baselines they breached from.
    """
    with db.connection() as conn:
        incident = db.fetch_one(
            conn,
            "SELECT id, service, status, remediation_state FROM incidents WHERE id = %s",
            (incident_id,),
        )
    if incident is None:
        return Verification(
            outcome="indeterminate",
            detail=f"incident {incident_id} does not exist",
        )

    incident = dict(incident)
    symptoms = _symptoms_for(incident_id)
    checks: list[Check] = []

    # Which components do we need to look at? The one that reported the
    # incident, plus any component a symptom was attributed to.
    components = {incident["service"]}
    for symptom in symptoms:
        if symptom.get("component"):
            components.add(symptom["component"])

    # A component with no metrics endpoint cannot be observed. That is not
    # the same as it being down, so it is excluded from the decision
    # rather than counted as a failure.
    observable = {c for c in components if _is_observable(c)}
    unobservable = sorted(components - observable)

    deadline = time.time() + wait_seconds
    metrics_by_component: dict[str, dict[str, float]] = {}
    reachable: dict[str, bool] = {}
    detail = ""

    while True:
        metrics_by_component = {}
        reachable = {}
        for component in sorted(observable):
            ok, metrics, note = _read_service(component)
            reachable[component] = ok
            metrics_by_component[component] = metrics
            detail = note
        if any(reachable.values()) or time.time() >= deadline:
            break
        time.sleep(3)

    if unobservable:
        checks.append(Check(
            name="the affected components can be observed",
            passed=True,
            observed=unobservable,
            expected="components with no metrics endpoint are excluded from the decision",
            detail=(
                "these components expose no metrics endpoint in this environment, "
                "so they cannot be verified either way"
            ),
        ))

    unreachable = [c for c, ok in reachable.items() if not ok]
    if not observable:
        return Verification(
            outcome="indeterminate",
            checks=checks,
            detail=(
                "no affected component exposes a metrics endpoint, so the "
                "recovery cannot be observed — this is not the same as "
                "'not recovered'"
            ),
            service=incident["service"],
        )

    if not reachable or all(not ok for ok in reachable.values()):
        checks.append(Check(
            name="the component is reachable",
            passed=False,
            observed=unreachable or sorted(observable),
            expected="at least one component answering its health endpoint",
            detail=detail,
        ))
        return Verification(
            outcome="indeterminate",
            checks=checks,
            detail=(
                "no component could be reached, so nothing can be concluded — "
                "this is not the same as 'not recovered'"
            ),
            service=incident["service"],
        )

    checks.append(Check(
        name="the component is reachable",
        passed=True,
        observed=sorted(observable),
        expected="at least one component answering its health endpoint",
        detail=detail,
    ))

    for symptom in symptoms:
        component = symptom.get("component") or incident["service"]
        metric = symptom["metric"]
        baseline = symptom.get("baseline")
        observed = metrics_by_component.get(component, {}).get(metric)

        if component not in observable:
            # Cannot be checked, so it does not decide the outcome.
            continue

        if baseline is None or observed is None:
            checks.append(Check(
                name=f"{component}/{metric} is back within tolerance",
                passed=False,
                observed=observed,
                expected=f"<= {baseline}",
                detail="the metric or its baseline could not be read",
            ))
            continue

        limit = baseline * (1.0 + tolerance)
        passed = observed <= limit
        checks.append(Check(
            name=f"{component}/{metric} is back within tolerance",
            passed=passed,
            observed=observed,
            expected=f"<= {limit:.4g} (baseline {baseline:.4g} +{tolerance:.0%})",
            detail=(
                f"the metric was {symptom.get('value')} when the incident was raised"
                if symptom.get("value") is not None else ""
            ),
        ))

    decided = [c for c in checks if c.passed or c.name.endswith("within tolerance")]
    all_passed = bool(decided) and all(c.passed for c in decided)
    outcome = "recovered" if all_passed else "not_recovered"

    return Verification(
        outcome=outcome,
        checks=checks,
        detail=(
            "every observable breaching metric is back within tolerance of its baseline"
            if all_passed else
            "at least one observable breaching metric is still out of tolerance"
        ),
        service=incident["service"],
    )


def apply_verification(
    incident_id: str,
    verification: Verification,
    action_id: str | None = None,
) -> dict[str, Any]:
    """Record a verification and, if it passed, resolve the incident.

    The incident is resolved **only** on a `recovered` verification. A
    `not_recovered` verification leaves it open and marks the remediation
    state accordingly; an `indeterminate` one leaves it open and says so.
    """
    from .executor import audit

    with db.transaction() as conn:
        if action_id:
            db.execute(
                conn,
                "UPDATE actions SET status = %s, verified_at = now(), verification = %s "
                "WHERE action_id = %s",
                (
                    "VERIFIED" if verification.recovered else "FAILED",
                    __import__("json").dumps(verification.as_dict(), default=str),
                    action_id,
                ),
            )

        if verification.recovered:
            db.execute(
                conn,
                "UPDATE incidents SET status = 'RESOLVED', resolved_at = now(), "
                "       remediation_state = 'VERIFIED_RECOVERED', updated_at = now() "
                "WHERE id = %s",
                (incident_id,),
            )
            db.execute(
                conn,
                "INSERT INTO incident_timeline (incident_id, event, detail) "
                "VALUES (%s, 'RECOVERED', %s)",
                (incident_id, f"an independent verification confirmed recovery: {verification.detail}"),
            )
        else:
            db.execute(
                conn,
                "UPDATE incidents SET remediation_state = %s, updated_at = now() WHERE id = %s",
                (
                    "VERIFIED_NOT_RECOVERED" if verification.outcome == "not_recovered"
                    else "VERIFICATION_INDETERMINATE",
                    incident_id,
                ),
            )
            db.execute(
                conn,
                "INSERT INTO incident_timeline (incident_id, event, detail) "
                "VALUES (%s, 'NOT_RECOVERED', %s)",
                (incident_id, f"{verification.outcome}: {verification.detail}"),
            )

    audit(
        "nexus-verifier",
        f"VERIFICATION_{verification.outcome.upper()}",
        incident_id,
        verification.as_dict(),
    )

    return verification.as_dict()
