"""The NEXUS operator CLI.

Port of the Node CLI (`cli/`) to Typer, per ADR 0010. The command surface is
frozen in `docs/cli-contract.md`; the baseline commands are listed there
with their replacements, and `tests/test_cli_surface.py` asserts the surface
does not drift.

Every command that returns data accepts `--json`, so the demo script and the
benchmark harness consume exactly the same interface an operator uses.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

import typer

from ..config import get_settings
from . import render
from .client import NexusClient, NexusError, clear_session, load_session, save_session

app = typer.Typer(
    name="nexus",
    help="NEXUS — incident intelligence and SRE triage.",
    no_args_is_help=True,
    add_completion=False,
)

auth_app = typer.Typer(help="Manage the operator session.")
incidents_app = typer.Typer(help="Inspect the incident ledger.")
monitor_app = typer.Typer(help="Run the monitoring daemon.")
worker_app = typer.Typer(help="Run the investigation worker and the outbox relay.")
relay_app = typer.Typer(help="Run the outbox relay.")
chaos_app = typer.Typer(help="Inject failures and report what the system did.")
actions_app = typer.Typer(help="Approve, execute and verify remediation actions.")
benchmark_app = typer.Typer(help="Measure reliability and the effect of scaling the workers.")
knowledge_app = typer.Typer(help="Search the runbook and postmortem knowledge base.")

app.add_typer(auth_app, name="auth")
app.add_typer(incidents_app, name="incidents")
app.add_typer(monitor_app, name="monitor")
app.add_typer(worker_app, name="worker")
app.add_typer(relay_app, name="relay")
app.add_typer(chaos_app, name="chaos")
app.add_typer(actions_app, name="actions")
app.add_typer(benchmark_app, name="benchmark")
app.add_typer(knowledge_app, name="knowledge")

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"


def configure_logging() -> None:
    """Send the application's log records to stdout.

    Without this, `logging.info(...)` goes nowhere — the root logger has
    no handler until something configures one. A worker that processes
    incidents silently is indistinguishable from a worker that is not
    running, which is the failure mode this project exists to detect.
    """
    import logging

    level = getattr(logging, get_settings().log_level.upper(), logging.INFO)
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=level,
            format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
            datefmt="%H:%M:%S",
            stream=sys.stdout,
        )
    else:
        root.setLevel(level)

    # httpx logs every request at INFO, which drowns the operator's output.
    # The interesting failures are already surfaced as exceptions.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    # The connection pool opening is not something an operator needs to see
    # every time a command touches the database.
    logging.getLogger("nexus.db").setLevel(logging.WARNING)


# ---------------------------------------------------------------------------
# Local stack management
# ---------------------------------------------------------------------------

def _compose(*args: str, capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), *args],
        cwd=str(REPO_ROOT),
        capture_output=capture,
        text=True,
    )


def _parse_compose_ps(stdout: str) -> list[dict]:
    """Parse `docker compose ps --format json`.

    Compose v2 emits **JSON Lines** — one object per container, not an array.
    Older versions emit a single JSON array. Both are accepted.
    """
    text = (stdout or "").strip()
    if not text:
        return []

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        pass
    else:
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return [data]

    services: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            services.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return services


def _healthy(services: list[dict]) -> bool:
    """Every service is running, and healthy if it declares a health check."""
    if not services:
        return False
    for service in services:
        if service.get("State") != "running":
            return False
        health = (service.get("Health") or "").strip()
        if health and health != "healthy":
            return False
    return True


@app.command("up")
def up(
    detach: bool = typer.Option(True, "--detach/--foreground", help="Return once healthy."),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for health checks."),
) -> None:
    """Start the local infrastructure and apply the schema."""
    render.banner("NEXUS // STARTING LOCAL STACK", "postgres + pgvector, redis, api, edge, fixtures")

    result = _compose("up", "-d")
    if result.returncode != 0:
        render.fail(f"docker compose failed:\n{result.stdout}\n{result.stderr}")
        return

    if wait:
        render.note("waiting for health checks...")
        deadline = time.time() + 90
        last: list[dict] = []
        while time.time() < deadline:
            ps = _compose("ps", "--format", "json")
            last = _parse_compose_ps(ps.stdout)
            if _healthy(last):
                break
            time.sleep(2)
        else:
            state = ", ".join(
                f"{s.get('Service')}={s.get('State')}/{s.get('Health') or '-'}" for s in last
            ) or "no containers reported"
            render.fail(f"services did not become healthy within 90s ({state})")
            return

    from .. import db

    try:
        result = db.migrate()
        render.note(f"schema applied: {result['version']} (pgvector={result['pgvector']})")
    except Exception as exc:  # pragma: no cover - depends on the environment
        render.fail(f"schema migration failed: {exc}")
        return

    try:
        from ..api.admin import seed

        seed()
        render.note("service registry seeded with the default topology")
    except Exception as exc:  # pragma: no cover - defensive
        render.note(f"[warn] could not seed the service registry: {exc}")

    render.ok("stack is up. The API, the edge and the workload fixtures are running.")


@app.command("down")
def down(volumes: bool = typer.Option(False, "--volumes", help="Also destroy data volumes.")) -> None:
    """Stop the local stack."""
    args = ["down", "--remove-orphans"]
    if volumes:
        args.append("--volumes")
    _compose(*args)
    render.ok("stack is down")


@app.command("migrate")
def migrate_command() -> None:
    """Apply the database schema and any pending migrations.

    Safe to run concurrently: the migration takes a PostgreSQL advisory
    lock, so the CLI and the API container can both migrate on start.
    """
    from .. import db

    try:
        result = db.migrate()
    except Exception as exc:  # pragma: no cover - depends on the environment
        render.fail(f"schema migration failed: {exc}")
        return

    render.ok(
        f"schema applied: {result['version']} (pgvector={result['pgvector']}, "
        f"migrations={result.get('migrations', [])})"
    )


@app.command("api")
def api(
    host: str = typer.Option(None, help="Bind host."),
    port: int = typer.Option(None, help="Bind port."),
    reload: bool = typer.Option(False, "--reload", help="Reload on code changes."),
) -> None:
    """Run the NEXUS API server."""
    import uvicorn

    cfg = get_settings()
    uvicorn.run(
        "nexus.api.app:app",
        host=host or cfg.api_host,
        port=port or cfg.api_port,
        reload=reload,
    )


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

@auth_app.command("register")
def auth_register(
    email: str = typer.Argument(..., help="Operator email."),
    password: str = typer.Argument(..., help="Password."),
    name: str = typer.Argument(..., help="Display name."),
    role: str = typer.Option("OPERATOR", "--role", help="ADMIN, OPERATOR or VIEWER."),
) -> None:
    """Register an operator account and start a session."""
    with NexusClient() as client:
        try:
            res = client.register(email, password, name, role)
        except NexusError as exc:
            render.fail(f"registration failed: {exc}")
            return

    save_session(res["sessionId"], res["user"])
    render.banner("NEXUS // AUTH", "operator registered")
    render.note(f"User ID:   {res['user']['id']}")
    render.note(f"Email:     {res['user']['email']}")
    render.note(f"Role:      {res['user']['role']}")
    render.note(f"Session:   {res['sessionId'][:16]}... (persisted in ~/.nexus/session.json)")


@auth_app.command("login")
def auth_login(
    email: str = typer.Argument(..., help="Operator email."),
    password: str = typer.Argument(..., help="Password."),
) -> None:
    """Authenticate and start a session."""
    with NexusClient() as client:
        try:
            res = client.login(email, password)
        except NexusError as exc:
            render.fail(f"authentication failed: {exc}")
            return

    save_session(res["sessionId"], res["user"])
    render.banner("NEXUS // AUTH", "login verified, session created")
    render.note(f"Operator:  {res['user']['name']} <{res['user']['email']}>")
    render.note(f"Role:      {res['user']['role']}")
    render.note(f"Session:   {res['sessionId'][:16]}... [TTL: 24h]")


@auth_app.command("logout")
def auth_logout() -> None:
    """Destroy the session and purge the local token."""
    try:
        with NexusClient() as client:
            client.logout()
    except NexusError:
        pass
    finally:
        clear_session()
        render.ok("active session destroyed and local token purged")


@auth_app.command("whoami")
def auth_whoami() -> None:
    """Show the current session."""
    local = load_session()
    if not local:
        render.banner("NEXUS // AUTH", "no active local session")
        render.note("Run 'nexus auth login'.")
        return

    with NexusClient() as client:
        try:
            res = client.whoami()
        except NexusError as exc:
            render.fail(f"session verification failed: {exc}")
            return

    user = res["user"]
    render.banner("NEXUS // ACTIVE SESSION")
    render.note(f"User ID:   {user.get('userId')}")
    render.note(f"Email:     {user.get('email')}")
    render.note(f"Name:      {user.get('name')}")
    render.note(f"Role:      {user.get('role')}")
    render.note(f"API:       {local.get('gateway')}")
    render.note(f"SessionId: {local['sessionId'][:16]}...")


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

@app.command("status")
def status(as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")) -> None:
    """Probe cluster health and show the topological service mesh."""
    with NexusClient() as client:
        try:
            health = client.health()
            services_res = client.services()
        except NexusError as exc:
            render.fail(str(exc))
            return

    services = services_res.get("data") or []

    if as_json:
        render.emit({"health": health, "services": services}, True)
        return

    render.banner("NEXUS // CLUSTER HEALTH & TOPOLOGICAL SERVICE MESH")
    badge = "[ONLINE]" if health.get("status") == "UP" else "[DEGRADED]"
    render.note(f"GATEWAY STATUS:  {badge}")
    render.note(f"DATABASE ENGINE: POSTGRES + PGVECTOR (STATE: {health.get('database', {}).get('state')})")
    redis_state = health.get("redis", {}).get("state", "UNKNOWN")
    render.note(f"COORDINATION:    REDIS:7 (STATE: {redis_state})")
    render.note(f"UPTIME:          {health.get('uptime', 0)}s")

    render.section(f"REGISTERED SERVICE NODES ({len(services)})")
    for svc in services:
        status_badge = {
            "HEALTHY": "[OK]   ",
            "DEGRADED": "[WARN] ",
            "UNHEALTHY": "[CRIT] ",
            "DOWN": "[CRIT] ",
        }.get(svc.get("status"), "[????]")
        deps = svc.get("dependencies") or []
        dep_text = "-> [" + ", ".join(deps) + "]" if deps else "-> [LEAF NODE]"
        render.note(f"{status_badge} {svc['id']:<20} {dep_text}")


# ---------------------------------------------------------------------------
# Incidents
# ---------------------------------------------------------------------------

@incidents_app.command("list")
def incidents_list(
    status_filter: Optional[str] = typer.Option(None, "--status", help="Filter by status."),
    severity: Optional[str] = typer.Option(None, "--severity", help="Filter by severity."),
    service: Optional[str] = typer.Option(None, "--service", help="Filter by service."),
    limit: int = typer.Option(50, "--limit", help="Maximum incidents to return."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """List incidents from the ledger."""
    with NexusClient() as client:
        try:
            res = client.incidents(status=status_filter, severity=severity, service=service, limit=limit)
        except NexusError as exc:
            render.fail(str(exc))
            return

    incidents = res.get("data") or []
    if as_json:
        render.emit(incidents, True)
        return

    render.banner(f"NEXUS // INCIDENT DOSSIER LEDGER ({len(incidents)} RECORDS)")
    if not incidents:
        render.note("[NO INCIDENTS RECORDED]")
        return

    rows = []
    for inc in incidents:
        detected = inc.get("detected_at")
        stamp = ""
        if detected:
            try:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(detected.timestamp()))
            except (AttributeError, OSError, ValueError):
                stamp = str(detected)
        rows.append([
            inc.get("id", ""),
            inc.get("severity", ""),
            inc.get("status", ""),
            inc.get("service", ""),
            stamp,
        ])
    render.table(["ID", "SEVERITY", "STATUS", "SERVICE", "DETECTED"], rows)


@incidents_app.command("show")
def incidents_show(
    incident_id: str = typer.Argument(..., help="Incident identifier."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Show the full dossier for one incident."""
    with NexusClient() as client:
        try:
            res = client.incident(incident_id)
        except NexusError as exc:
            render.fail(str(exc))
            return

    inc = res.get("data") or {}
    if as_json:
        render.emit(inc, True)
        return

    render.banner(f"NEXUS // INCIDENT DOSSIER: {inc.get('id')}")
    render.note(f"SERVICE:   {str(inc.get('service', '')).upper()}")
    render.note(f"SEVERITY:  [{inc.get('severity')}]")
    render.note(f"STATUS:    [{inc.get('status')}]")
    render.note(f"DETECTED:  {inc.get('detected_at')}")
    if inc.get("resolved_at"):
        render.note(f"RESOLVED:  {inc.get('resolved_at')}")

    timeline = inc.get("timeline") or []
    if timeline:
        render.section(f"TIMELINE ({len(timeline)})")
        for entry in timeline:
            render.note(f"{entry.get('at')}  {entry.get('event')}  {entry.get('detail') or ''}")

    evidence = inc.get("evidence") or {}
    total = sum(len(v) for v in evidence.values())
    if total:
        render.section(f"EVIDENCE MATRIX ({total} SIGNALS)")
        for kind, items in evidence.items():
            render.note(f"[{kind}] ({len(items)})")
            for item in items[:10]:
                provenance = item.get("provenance") or {}
                detail = {k: v for k, v in item.items() if k != "provenance"}
                observed = provenance.get("observed_value")
                baseline = provenance.get("baseline_value")
                render.note(
                    f"   - source={provenance.get('source', 'unknown')}"
                    f" at={provenance.get('observed_at')}"
                    f" observed={observed} baseline={baseline}"
                )
                if detail:
                    render.note(f"     {json.dumps(detail, default=str)[:400]}")

    diagnoses = inc.get("diagnoses") or []
    if diagnoses:
        latest = diagnoses[0]
        render.section("DIAGNOSIS")
        candidates = latest.get("candidates") or {}
        for cause, prob in sorted(candidates.items(), key=lambda kv: kv[1], reverse=True):
            pct = float(prob) * 100
            marker = " <-- [PRIMARY HYPOTHESIS]" if cause == latest.get("root_cause") else ""
            render.note(f"{cause.upper():<20} {render.bar(pct)} {pct:.1f}%{marker}")
        if latest.get("abstained"):
            render.note(f"ABSTAINED: {latest.get('abstain_reason')}")
        if latest.get("explanation"):
            render.note(f"BRIEF: {latest['explanation']}")

    actions = inc.get("actions") or []
    if actions:
        render.section(f"PROPOSED ACTIONS ({len(actions)})")
        for act in actions:
            render.note(
                f"   - {act.get('action_name')} [{act.get('status')}] "
                f"id={act.get('action_id', '')[:16]}"
            )


@incidents_app.command("triage")
def incidents_triage(incident_id: str = typer.Argument(..., help="Incident identifier.")) -> None:
    """Alias for 'incidents show', kept for baseline compatibility."""
    incidents_show(incident_id, as_json=False)


@app.command("triage")
def triage(incident_id: str = typer.Argument(..., help="Incident identifier.")) -> None:
    """Inspect the forensic dossier for one incident (baseline command)."""
    incidents_show(incident_id, as_json=False)


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------

from . import ops  # noqa: E402

app.command("stress")(ops.stress)
app.command("evaluate")(ops.evaluate)
app.command("onboard")(ops.onboard)
app.command("replay")(ops.replay)
app.command("traces")(ops.traces)
monitor_app.command("start")(ops.monitor_start)
monitor_app.command("status")(ops.monitor_status)
worker_app.command("start")(ops.worker_start)
worker_app.command("status")(ops.worker_status)
relay_app.command("start")(ops.relay_start)
chaos_app.command("list")(ops.chaos_list)
chaos_app.command("test")(ops.chaos_test)
knowledge_app.command("search")(ops.knowledge_search)
actions_app.command("list")(ops.actions_list)
actions_app.command("show")(ops.actions_show)
actions_app.command("approve")(ops.actions_approve)
actions_app.command("reject")(ops.actions_reject)
actions_app.command("execute")(ops.actions_execute)
actions_app.command("verify")(ops.actions_verify)
incidents_app.command("verify")(ops.incidents_verify)
chaos_app.command("catalog")(ops.chaos_catalog)
chaos_app.command("inject")(ops.chaos_inject)
benchmark_app.command("reliability")(ops.benchmark_reliability)
benchmark_app.command("load")(ops.benchmark_load)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def main() -> None:
    configure_logging()
    try:
        app()
    except NexusError as exc:
        render.fail(str(exc))
        sys.exit(1)


if __name__ == "__main__":
    main()
