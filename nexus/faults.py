"""The fault catalogue.

ADR 0009: every fault is a declarative document containing its injection
procedure, its revert procedure, and its ground truth — including
machine-checkable assertions.

Three properties follow from that shape, and each one fixes a way this kind
of tooling usually goes wrong:

1. **The injection and the assertion live in the same document.** A
   scenario cannot assert something it does not also break. The benchmark
   harness is generated from the same files that perform the injection, so
   the test and the fault cannot drift apart.

2. **Every scenario declares how to undo itself.** Without a revert, scenario
   *N* runs against the wreckage of scenario *N-1*, and the benchmark
   measures compounding damage rather than the system.

3. **Ground truth is separate from the evidence.** The `ground_truth`
   block is used only to score the result. It is never visible to the
   diagnosis path — the same separation the claims audit insisted on for the
   benchmark datasets.

## The `not_root_cause` field

This is the important one. It encodes the distinction between the symptom
and the cause: a 502 at the edge is a symptom, and the exhausted pool
behind it is the cause. A scenario that only said "the root cause is redis"
would not check that the engine had *not* blamed the edge.

## Injection kinds

| kind | how it works | privileges |
| --- | --- | --- |
| `app_fault` | `POST /admin/fault` on the fixture — slow, crash, leak | none |
| `container` | `docker stop/start/kill/pause/unpause/disconnect` | docker CLI |
| `http_request` | a request with a specific body | none |
| `multi` | several steps, in order | as each step needs |

The `app_fault` kind is preferred where it applies: it needs no privileged
access, it is reversible exactly, and it does not require the Docker socket
to be handed to anything.
"""

from __future__ import annotations

import json
import logging
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
CATALOGUE_DIR = REPO_ROOT / "chaos" / "catalog"

# The container name prefix for the compose project.
CONTAINER_PREFIX = "nexus-"


@dataclass
class Scenario:
    """One fault scenario from the catalogue."""

    id: str
    layer: str = "nexus"
    description: str = ""
    inject: dict[str, Any] = field(default_factory=dict)
    revert: dict[str, Any] = field(default_factory=dict)
    ground_truth: dict[str, Any] = field(default_factory=dict)
    assertions: list[dict[str, Any]] = field(default_factory=list)
    source: str = ""

    @property
    def expected_root_cause(self) -> str | None:
        return self.ground_truth.get("root_cause")

    @property
    def not_root_cause(self) -> list[str]:
        return list(self.ground_truth.get("not_root_cause") or [])

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "layer": self.layer,
            "description": self.description.strip(),
            "expected_root_cause": self.expected_root_cause,
            "not_root_cause": self.not_root_cause,
            "assertions": self.assertions,
            "source": self.source,
        }


def load_catalogue(directory: Path | None = None) -> list[Scenario]:
    """Load every scenario in the catalogue."""
    directory = directory or CATALOGUE_DIR
    if not directory.exists():
        return []

    scenarios: list[Scenario] = []
    for path in sorted(directory.glob("*.yaml")) + sorted(directory.glob("*.yml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        for entry in raw:
            if not isinstance(entry, dict) or "id" not in entry:
                continue
            scenarios.append(Scenario(
                id=entry["id"],
                layer=entry.get("layer", "nexus"),
                description=entry.get("description", ""),
                inject=entry.get("inject") or {},
                revert=entry.get("revert") or {},
                ground_truth=entry.get("ground_truth") or {},
                assertions=entry.get("assertions") or [],
                source=path.name,
            ))
    return scenarios


def get_scenario(scenario_id: str, directory: Path | None = None) -> Scenario:
    for scenario in load_catalogue(directory):
        if scenario.id == scenario_id:
            return scenario
    raise KeyError(f"unknown scenario '{scenario_id}'")


# ---------------------------------------------------------------------------
# The injector
# ---------------------------------------------------------------------------

def _container_name(target: str) -> str:
    if target.startswith(CONTAINER_PREFIX):
        return target
    return f"{CONTAINER_PREFIX}{target}"


def _service_endpoint(target: str) -> tuple[str, int] | None:
    """Where a service can be reached *from the host*.

    The injector runs on the host, where the compose service names do not
    resolve, so it uses the published address rather than the in-network
    one. The executor and the verifier run inside the network and use the
    in-network address instead — the registry records both.
    """
    from . import db

    with db.connection() as conn:
        row = db.fetch_one(
            conn,
            "SELECT public_host, public_port, host, port FROM services WHERE id = %s",
            (target,),
        )
    if not row:
        return None
    host = row.get("public_host") or row.get("host")
    port = row.get("public_port") or row.get("port")
    if not host or not port:
        return None
    return str(host), int(port)


# Targets that are compose *services* rather than named containers. The
# worker is scaled, so its containers are nexus-worker-1, nexus-worker-2,
# ... and stopping it means stopping the service.
COMPOSE_SERVICES = {"worker": "worker", "relay": "relay"}


def _compose_service(service: str, action: str) -> dict[str, Any]:
    """Stop, start or pause a whole compose service."""
    command = {
        "stop": ["stop"],
        "start": ["start"],
        "restart": ["restart"],
        "pause": ["pause"],
        "unpause": ["unpause"],
    }.get(action)
    if command is None:
        return {"ok": False, "detail": f"unknown service action '{action}'"}

    try:
        result = subprocess.run(
            ["docker", "compose", "-f", str(REPO_ROOT / "docker-compose.yml"), *command, service],
            cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=180,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "detail": str(exc)}

    return {
        "ok": result.returncode == 0,
        "command": f"docker compose {' '.join(command)} {service}",
        "stderr": (result.stderr or "").strip()[-300:],
    }


def _docker(*args: str, timeout: int = 90) -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "detail": str(exc)}
    return {
        "ok": result.returncode == 0,
        "command": "docker " + " ".join(args),
        "returncode": result.returncode,
        "stdout": (result.stdout or "").strip()[-400:],
        "stderr": (result.stderr or "").strip()[-400:],
    }


def _apply_fault(spec: dict[str, Any]) -> dict[str, Any]:
    """Apply one injection step."""
    kind = spec.get("kind")

    if kind == "app_fault":
        target = spec["target"]
        endpoint = _service_endpoint(target)
        if endpoint is None:
            return {"ok": False, "detail": f"'{target}' has no recorded endpoint"}
        host, port = endpoint
        try:
            response = httpx.post(
                f"http://{host}:{port}/admin/fault",
                json={
                    "mode": spec.get("mode", "normal"),
                    "delay_ms": spec.get("delay_ms", 0),
                    "bytes": spec.get("bytes"),
                },
                timeout=15,
            )
        except httpx.HTTPError as exc:
            return {"ok": False, "detail": f"the fault request did not reach {target}: {exc}"}
        return {
            "ok": response.status_code < 300,
            "command": f"POST http://{host}:{port}/admin/fault",
            "detail": response.text[:200],
        }

    if kind == "container":
        raw_target = spec["target"]
        action = spec.get("action", "stop")
        if raw_target in COMPOSE_SERVICES:
            return _compose_service(COMPOSE_SERVICES[raw_target], action)
        target = _container_name(raw_target)
        if action == "disconnect":
            network = "nexus_default"
            return _docker("network", "disconnect", network, target)
        if action == "connect":
            network = "nexus_default"
            return _docker("network", "connect", network, target)
        if action == "kill":
            return _docker("kill", target)
        if action in {"stop", "start", "pause", "unpause", "restart"}:
            return _docker(action, target)
        return {"ok": False, "detail": f"unknown container action '{action}'"}

    if kind == "http_request":
        target = spec["target"]
        endpoint = _service_endpoint(target)
        if endpoint is None:
            return {"ok": False, "detail": f"'{target}' has no recorded endpoint"}
        host, port = endpoint
        path = spec.get("path", "/")
        method = spec.get("method", "POST")
        try:
            response = httpx.request(
                method,
                f"http://{host}:{port}{path}",
                json=spec.get("body"),
                timeout=spec.get("timeout_seconds", 30),
            )
        except httpx.HTTPError as exc:
            return {"ok": False, "detail": str(exc)}
        return {
            "ok": response.status_code < 500,
            "command": f"{method} http://{host}:{port}{path}",
            "detail": f"HTTP {response.status_code}",
        }

    if kind == "multi":
        outcomes = []
        for step in spec.get("steps") or []:
            outcomes.append(_apply_fault(step))
        return {"ok": all(o.get("ok") for o in outcomes), "steps": outcomes}

    return {"ok": False, "detail": f"unknown injection kind '{kind}'"}


def inject(scenario: Scenario) -> dict[str, Any]:
    """Inject the scenario's fault."""
    return _apply_fault(scenario.inject)


def revert(scenario: Scenario) -> dict[str, Any]:
    """Undo the scenario's fault."""
    if not scenario.revert:
        return {"ok": True, "detail": "the scenario declares no revert"}
    return _apply_fault(scenario.revert)


# ---------------------------------------------------------------------------
# Observation
# ---------------------------------------------------------------------------

def _incident_count() -> int:
    from . import db

    with db.connection() as conn:
        return db.fetch_one(conn, "SELECT count(*) AS n FROM incidents")["n"]


def _latest_incident() -> dict | None:
    from . import db

    with db.connection() as conn:
        row = db.fetch_one(
            conn,
            "SELECT id, service, severity, status, summary, remediation_state, created_at "
            "FROM incidents ORDER BY created_at DESC LIMIT 1",
        )
    return dict(row) if row else None


def _latest_diagnosis(incident_id: str) -> dict | None:
    from . import db

    with db.connection() as conn:
        row = db.fetch_one(
            conn,
            "SELECT root_cause, confidence, abstained, abstain_reason, candidates, explanation "
            "FROM diagnoses WHERE incident_id = %s ORDER BY created_at DESC, id DESC LIMIT 1",
            (incident_id,),
        )
    if not row:
        return None
    diagnosis = dict(row)
    candidates = diagnosis.get("candidates")
    if isinstance(candidates, str):
        try:
            diagnosis["candidates"] = json.loads(candidates)
        except json.JSONDecodeError:
            diagnosis["candidates"] = {}
    return diagnosis


def _outbox_state() -> dict[str, int]:
    from . import db

    with db.connection() as conn:
        unpublished = db.fetch_one(
            conn, "SELECT count(*) AS n FROM outbox WHERE published_at IS NULL"
        )["n"]
        dead = db.fetch_one(conn, "SELECT count(*) AS n FROM dead_letters")["n"]
    return {"unpublished": unpublished, "dead_letters": dead}


def _trigger_match(incident_id: str, trigger: dict[str, Any]) -> bool:
    """Did the investigation find a request matching the trigger?

    The trigger's `match` block names the path and a body fragment. The
    investigation's trace evidence carries the trace id of the requests that
    were running through the affected component — and the trace id is what
    ties the request back to the symptom.
    """
    import json as _json

    from . import db

    path = (trigger.get("match") or {}).get("path")
    fragment = (trigger.get("match") or {}).get("body_contains")

    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT payload FROM evidence WHERE incident_id = %s AND kind = 'trace'",
            (incident_id,),
        )

    for row in rows:
        payload = row["payload"]
        if isinstance(payload, str):
            try:
                payload = _json.loads(payload)
            except _json.JSONDecodeError:
                continue
        attributes = (payload or {}).get("attributes") or {}
        url = str(attributes.get("http.url") or attributes.get("http.route") or "")
        if path and path not in url:
            continue
        if fragment and fragment not in _json.dumps(payload, default=str):
            continue
        return True
    return False


# ---------------------------------------------------------------------------
# The assertion checks
# ---------------------------------------------------------------------------

def check_assertions(scenario: Scenario, incident: dict | None) -> list[dict[str, Any]]:
    """Check the scenario's assertions against what actually happened."""
    results: list[dict[str, Any]] = []

    for assertion in scenario.assertions:
        for key, expected in assertion.items():
            if key == "diagnosis.top1":
                diagnosis = _latest_diagnosis(incident["id"]) if incident else None
                actual = diagnosis.get("root_cause") if diagnosis else None
                results.append({
                    "assertion": key,
                    "expected": expected,
                    "actual": actual,
                    "passed": actual == expected,
                })

            elif key == "diagnosis.excludes":
                diagnosis = _latest_diagnosis(incident["id"]) if incident else None
                actual = diagnosis.get("root_cause") if diagnosis else None
                results.append({
                    "assertion": key,
                    "expected": f"not in {expected}",
                    "actual": actual,
                    "passed": actual not in expected,
                })

            elif key == "incident.created":
                results.append({
                    "assertion": key,
                    "expected": expected,
                    "actual": incident is not None,
                    "passed": (incident is not None) == bool(expected),
                })

            elif key == "attribution.trigger_matched":
                trigger = scenario.ground_truth.get("trigger_request") or {}
                actual = _trigger_match(incident["id"], trigger) if incident else False
                results.append({
                    "assertion": key,
                    "expected": expected,
                    "actual": actual,
                    "passed": actual == bool(expected),
                })

            elif key == "reliability.no_lost_jobs":
                state = _outbox_state()
                actual = state["unpublished"] == 0 and state["dead_letters"] == 0
                results.append({
                    "assertion": key,
                    "expected": expected,
                    "actual": actual,
                    "passed": actual == bool(expected),
                    "detail": state,
                })

            else:
                results.append({
                    "assertion": key,
                    "expected": expected,
                    "actual": None,
                    "passed": False,
                    "detail": "unknown assertion",
                })

    return results


# ---------------------------------------------------------------------------
# Running a scenario
# ---------------------------------------------------------------------------

def run(
    scenario_or_id: str | Scenario,
    detect_seconds: float = 45.0,
    settle_seconds: float = 8.0,
) -> dict[str, Any]:
    """Inject, observe, assert, and revert.

    The revert happens in a `finally`, so a failed assertion never leaves the
    system broken for the next scenario. Accepts either a Scenario or its id.
    """
    if isinstance(scenario_or_id, str):
        scenario = get_scenario(scenario_or_id)
    else:
        scenario = scenario_or_id

    started = time.perf_counter()
    before = _incident_count()

    injection = inject(scenario)
    checks: list[dict[str, Any]] = []
    incident = None

    try:
        if not injection.get("ok"):
            return {
                "scenario": scenario.id,
                "layer": scenario.layer,
                "injected": scenario.description.strip(),
                "error": f"the injection failed: {injection.get('detail')}",
                "checks": checks,
                "passed": False,
            }

        # Wait for the system to notice.
        deadline = time.time() + detect_seconds
        while time.time() < deadline:
            if _incident_count() > before:
                incident = _latest_incident()
                break
            time.sleep(1.0)

        if incident:
            # Give the worker a moment to finish diagnosing it.
            deadline = time.time() + 20
            while time.time() < deadline:
                if _latest_diagnosis(incident["id"]):
                    break
                time.sleep(1.0)

        checks = check_assertions(scenario, incident)

        return {
            "scenario": scenario.id,
            "layer": scenario.layer,
            "injected": scenario.description.strip(),
            "expected_root_cause": scenario.expected_root_cause,
            "incident": incident,
            "checks": checks,
            "passed": bool(checks) and all(c["passed"] for c in checks),
            "duration_seconds": round(time.perf_counter() - started, 2),
        }
    finally:
        revert(scenario)
        time.sleep(settle_seconds)


def run_suite(
    directory: Path | None = None,
    scenario_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Run a set of scenarios, restoring the system between each.

    The restoration is the point: a scenario that cannot be undone
    contaminates every scenario after it.
    """
    scenarios = load_catalogue(directory)
    if scenario_ids:
        wanted = set(scenario_ids)
        scenarios = [s for s in scenarios if s.id in wanted]

    reports = []
    for scenario in scenarios:
        log.info("running the fault scenario %s", scenario.id)
        reports.append(run(scenario))
    return reports
