"""Operator commands that operate on the running system.

Separated from `app.py` for readability; the commands are registered onto the
Typer app there.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Optional

import httpx
import typer

from .. import evaluate as evaluate_mod
from ..config import get_settings
from . import render
from .client import NexusClient, NexusError, get_api_url

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


# ---------------------------------------------------------------------------
# stress
# ---------------------------------------------------------------------------

def stress(
    url: str = typer.Option("http://localhost:8080/orders", "--url", "-u", help="Target endpoint."),
    requests: int = typer.Option(300, "--requests", "-r", help="Total requests to dispatch."),
    concurrency: int = typer.Option(50, "--concurrency", "-c", help="Concurrent workers."),
    method: str = typer.Option("POST", "--method", "-m", help="HTTP method."),
    data: Optional[str] = typer.Option(None, "--data", "-d", help="Request body as JSON."),
    timeout_s: float = typer.Option(4.0, "--timeout", help="Per-request timeout in seconds."),
    trace: bool = typer.Option(True, "--trace/--no-trace", help="Originate a W3C trace per request."),
) -> None:
    """Generate concurrent HTTP load and report the latency distribution.

    Each request carries its own W3C `traceparent`, so every request is a
    separate trace that the whole chain joins. That is what makes it
    possible to ask "which request caused this?" after the fact.
    """
    body = data.encode() if data else json.dumps({"amount": 120, "items": ["sku_load_1"]}).encode()
    parsed = httpx.URL(url)

    render.banner("NEXUS // CONCURRENT LOAD GENERATOR")
    render.note(f"TARGET ENDPOINT:    {url}")
    render.note(f"METHOD:             {method.upper()}")
    render.note(f"TOTAL REQUESTS:     {requests}")
    render.note(f"CONCURRENCY:        {concurrency}")
    render.note(f"TRACE ORIGINATION:  {'on (one trace per request)' if trace else 'off'}")

    latencies: list[float] = []
    errors: dict[str, int] = {}
    successes = 0
    failures = 0
    dispatched = 0
    trace_ids: list[str] = []
    lock = __import__("threading").Lock()

    def worker() -> None:
        nonlocal dispatched, successes, failures
        with httpx.Client(timeout=timeout_s) as client:
            while True:
                with lock:
                    if dispatched >= requests:
                        return
                    dispatched += 1

                headers = {"Content-Type": "application/json"}
                traceparent = None
                if trace:
                    from ..trace import new_traceparent

                    traceparent = new_traceparent()
                    headers["traceparent"] = traceparent

                started = time.perf_counter()
                try:
                    response = client.request(
                        method.upper(), str(parsed), content=body, headers=headers,
                    )
                    elapsed = (time.perf_counter() - started) * 1000
                    with lock:
                        latencies.append(elapsed)
                        if traceparent:
                            trace_ids.append(traceparent.split("-")[1])
                        if 200 <= response.status_code < 400:
                            successes += 1
                        else:
                            failures += 1
                            key = f"HTTP {response.status_code}"
                            errors[key] = errors.get(key, 0) + 1
                except Exception as exc:
                    elapsed = (time.perf_counter() - started) * 1000
                    with lock:
                        latencies.append(elapsed)
                        failures += 1
                        key = type(exc).__name__
                        errors[key] = errors.get(key, 0) + 1

    start = time.perf_counter()
    threads = [__import__("threading").Thread(target=worker) for _ in range(concurrency)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    elapsed_s = time.perf_counter() - start

    latencies.sort()
    def pct(p: float) -> float:
        return latencies[min(len(latencies) - 1, int(len(latencies) * p))] if latencies else 0.0

    render.banner("LOAD TEST RESULTS")
    render.note(f"DURATION:           {elapsed_s:.2f} s")
    render.note(f"THROUGHPUT:         {requests / max(elapsed_s, 0.001):.1f} req/s")
    render.note(f"SUCCESSFUL (2xx):   {successes} ({successes / max(requests, 1):.1%})")
    render.note(f"FAILED:             {failures} ({failures / max(requests, 1):.1%})")
    render.note(f"LATENCY P50:        {pct(0.50):.1f} ms")
    render.note(f"LATENCY P90:        {pct(0.90):.1f} ms")
    render.note(f"LATENCY P99:        {pct(0.99):.1f} ms")
    if errors:
        render.note("ERROR BREAKDOWN:")
        for key, count in sorted(errors.items(), key=lambda kv: -kv[1]):
            render.note(f"   - {key}: {count}")
    if trace_ids:
        render.note(f"TRACES ORIGINATED:  {len(trace_ids)}")
        render.note(f"  first:             {trace_ids[0]}")
        render.note(f"  inspect with:      nexus traces {trace_ids[0]}")


# ---------------------------------------------------------------------------
# evaluate
# ---------------------------------------------------------------------------

def evaluate(
    dataset: Optional[Path] = typer.Option(None, "--dataset", "-d", help="Labelled JSON dataset, or 'synthetic'."),
    count: int = typer.Option(400, "--count", "-c", help="Scenarios to generate for the synthetic benchmark."),
    seed: int = typer.Option(0, "--seed", help="Generator seed."),
    amplify: float = typer.Option(0.0, "--amplify", help="Fraction of scenarios where a victim looks worse than the cause."),
    regime: str = typer.Option("decay", "--regime", help="Synthetic regime: decay | retry_storm | packet_loss."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Evaluate the diagnosis engine against a labelled dataset.

    `--dataset synthetic` runs the generated benchmark: three engines over
    the same held-out scenarios, with the calibration metrics, the leakage
    checks, the sensitivity analysis and the retrieval ablation.

    Any other path is a labelled JSON dataset. Its provenance is read from
    `datasets/MANIFEST.json` and printed, and label leakage is detected and
    reported before the numbers are shown.
    """
    from .. import evaluate as evaluate_mod

    if dataset is not None and str(dataset).lower().startswith("synthetic"):
        _evaluate_synthetic(count=count, seed=seed, amplify=amplify, regime=regime, as_json=as_json)
        return

    if dataset is not None and str(dataset).lower().startswith("rcaeval"):
        _evaluate_rcaeval(
            suite="RE2", system="ob",
            limit=count if count != 400 else None,
            as_json=as_json,
        )
        return
    if dataset is None:
        dataset = REPO_ROOT / "datasets" / "benchmark_real_traces.json"

    path = Path(dataset)
    if not path.exists():
        render.fail(f"dataset not found: {path}")
        return

    try:
        loaded = evaluate_mod.load_dataset(path)
    except Exception as exc:
        render.fail(f"could not read the dataset: {exc}")
        return

    if not loaded.records:
        render.fail(f"{path.name} contains no records")
        return

    def diagnoser(record: dict[str, Any]) -> dict[str, Any]:
        from .. import diagnosis

        return diagnosis.diagnose(
            service=record.get("service", "unknown"),
            symptoms=record.get("symptoms", []),
            logs=record.get("logs", []),
        )

    result = evaluate_mod.evaluate_dataset(loaded, diagnoser)

    if as_json:
        render.emit({
            "dataset": loaded.name,
            "provenance": loaded.provenance,
            "origin": loaded.origin,
            "leakage": {
                "detected": result.leakage.leaked if result.leakage else False,
                "detail": result.leakage.summary() if result.leakage else "",
            },
            "total": result.total,
            "top1_accuracy": result.top1_accuracy,
            "top3_recall": result.top3_recall,
            "macro_f1": result.macro_f1,
            "per_class": result.per_class,
            "mismatches": result.mismatches,
        }, True)
        return

    print(evaluate_mod.render_report(result))


def _evaluate_rcaeval(
    suite: str = "RE2",
    system: str = "ob",
    limit: int | None = None,
    as_json: bool = False,
) -> None:
    from .. import rcaeval as rcaeval_mod

    render.note("downloading " + suite + "-" + system.upper() +
                " from Hugging Face (cached after first run)...")
    result = rcaeval_mod.run_evaluation(suite=suite, system=system, limit=limit)

    if "error" in result:
        render.fail(result["error"])
        return

    if as_json:
        render.emit(result)
        return

    print()
    print("=" * 78)
    print("  RCAEval  [" + result["suite"] + "-" + result["system"].upper() + "]  "
          "n=" + str(result["n_cases"]) + "  EXTERNAL (RCAEval, MIT licence)")
    print("=" * 78)
    print("  Top-1 accuracy:      " + "{:.1%}".format(result["top1_accuracy"]) +
          "  (Wilson 95% CI: {:.1%} - {:.1%})".format(result["top1_wilson_ci"][0], result["top1_wilson_ci"][1]))
    print("  Top-3 accuracy:      " + "{:.1%}".format(result["top3_accuracy"]))
    print("  Abstention rate:     " + "{:.1%}".format(result["abstention_rate"]))
    print("  Avg confidence:      " + "{:.3f}".format(result["avg_confidence"]))
    if result.get("per_fault"):
        print()
        print("  Per-fault breakdown:")
        for fault, stats in result["per_fault"].items():
            print("    {:12s} top1={:.1%}  top3={:.1%}  n={}".format(
                fault, stats["top1_accuracy"], stats["top3_accuracy"], stats["n"]))
    print()

    for r in result["results"][:20]:
        icon = "PASS" if r["match"] else "FAIL"
        print("  [" + icon + "] " + r["case"].ljust(36) +
              " truth=" + str(r["truth"]).ljust(20) +
              " pred=" + str(r["predicted"] or "None").ljust(20) +
              " conf=" + "{:.2f}".format(r["confidence"]))
    if len(result["results"]) > 20:
        print("  ... and " + str(len(result["results"]) - 20) + " more")

    print()
    print("  Note: this is real data. The engine never sees the label during")
    print("  diagnosis; the label is used only to score the result.")


def _evaluate_synthetic(count: int, seed: int, amplify: float, regime: str, as_json: bool) -> None:
    """The synthetic benchmark."""
    from .. import bench

    report = bench.run(count=count, seed=seed, amplify_rate=amplify, regime=regime)

    if as_json:
        render.emit(report.as_dict(), True)
        return

    print(bench.render(report))


def replay(
    file_path: Path = typer.Argument(..., help="Incident JSON file to ingest."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Ingest an external incident document and show the resulting dossier."""
    path = Path(file_path)
    if not path.exists():
        render.fail(f"file not found: {path}")
        return

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        render.fail(f"could not parse {path}: {exc}")
        return

    symptoms = payload.get("symptoms", [])
    logs = payload.get("logs", [])

    render.banner("NEXUS // TELEMETRY REPLAY")
    render.note(f"SOURCE FILE:    {path.name}")
    render.note(f"INGESTION ORIGIN: {payload.get('source', 'unknown')}")
    render.note(f"CLUSTER:        {payload.get('cluster', 'unknown')}")
    render.note(f"INCIDENT ID:    {payload.get('incident_id', 'unknown')}")
    render.note(f"TARGET NODE:    {str(payload.get('service', '')).upper()}")
    render.note(f"TIMESTAMP:      {payload.get('timestamp', 'unknown')}")
    render.section(f"RECORDED SYMPTOMS ({len(symptoms)})")
    for symptom in symptoms:
        render.note(
            f"   * {symptom.get('metric', ''):<24} : {symptom.get('value')} "
            f"[BASELINE: {symptom.get('baseline')}] (Z={symptom.get('zScore')})"
        )
    if logs:
        render.section(f"LOG SIGNATURES ({len(logs)})")
        for entry in logs:
            render.note(f"   > {entry}")

    incident_id = payload.get("incident_id")
    service = payload.get("service")
    if incident_id and service:
        try:
            with NexusClient() as client:
                res = client.create_incident(
                    id=incident_id,
                    service=service,
                    severity=payload.get("severity", "MEDIUM"),
                    symptoms=symptoms,
                    initialTimelineDetail=(
                        f"Replayed from {path.name} (source: {payload.get('source', 'unknown')})"
                    ),
                )
            render.note(f"INCIDENT: {res['data']['id']} — persisted and queued for investigation")
        except NexusError as exc:
            render.note(f"[WARN] could not persist the incident: {exc}")

    if as_json:
        render.emit(payload, True)


# ---------------------------------------------------------------------------
# monitor
# ---------------------------------------------------------------------------

def monitor_start(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Topology manifest."),
    interval: int = typer.Option(1500, "--interval", "-i", help="Polling interval in ms."),
    ticks: Optional[int] = typer.Option(None, "--ticks", "-t", help="Stop after N ticks."),
    api_url: Optional[str] = typer.Option(None, "--api-url", help="NEXUS API base URL."),
) -> None:
    """Run the monitoring daemon in the foreground."""
    from ..monitor import run_daemon

    run_daemon(config_path=config, interval_ms=interval, max_ticks=ticks, api_url=api_url)


def monitor_status(as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")) -> None:
    """Show whether the monitoring daemon is running and what it has seen."""
    import subprocess

    try:
        result = subprocess.run(
            ["docker", "ps", "--filter", "name=nexus-monitor", "--format", "{{.Names}}\t{{.Status}}"],
            capture_output=True, text=True, timeout=5,
        )
        running = bool(result.stdout.strip())
        detail = result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        running, detail = False, ""

    with_nexus = None
    try:
        with NexusClient() as client:
            with_nexus = client.health().get("status")
    except NexusError:
        pass

    if as_json:
        render.emit({"monitor_running": running, "detail": detail, "api": with_nexus}, True)
        return

    render.banner("NEXUS // MONITOR STATUS")
    render.note(f"DAEMON:  {'RUNNING' if running else 'NOT RUNNING'} {detail}")
    render.note(f"API:     {with_nexus or 'UNREACHABLE'}")
    render.note("Run 'nexus monitor start' in a separate terminal to observe live incidents.")


# ---------------------------------------------------------------------------
# worker and relay
# ---------------------------------------------------------------------------

def worker_start(
    name: Optional[str] = typer.Option(None, "--name", help="Worker identity."),
    ticks: Optional[int] = typer.Option(None, "--ticks", help="Stop after N polls."),
    block_ms: int = typer.Option(1000, "--block-ms", help="Read timeout in ms."),
) -> None:
    """Run an investigation worker.

    The worker consumes jobs from Redis Streams, investigates them, and
    acknowledges them only after the result has been committed.
    """
    from ..worker import InvestigationWorker

    worker = InvestigationWorker(name=name, max_ticks=ticks, block_ms=block_ms)
    render.banner("NEXUS // INVESTIGATION WORKER", f"{worker.name} on {worker.group}")
    try:
        worker.run()
    except KeyboardInterrupt:  # pragma: no cover - interactive
        render.ok(f"worker stopped (processed={worker.processed})")


def relay_start(
    batches: Optional[int] = typer.Option(None, "--batches", help="Stop after N batches."),
    interval_ms: int = typer.Option(250, "--interval-ms", help="Poll interval in ms."),
) -> None:
    """Run the outbox relay.

    The relay moves committed events from the `outbox` table into Redis
    Streams. It is a separate process from the API on purpose: the API must
    stay responsive, and the relay may block on a database or a broker for
    as long as it likes without affecting anyone.
    """
    from ..relay import OutboxRelay

    relay = OutboxRelay(interval_ms=interval_ms)
    render.banner("NEXUS // OUTBOX RELAY", "outbox -> Redis Streams")
    try:
        relay.run(max_batches=batches)
    except KeyboardInterrupt:  # pragma: no cover - interactive
        render.ok(f"relay stopped (published={relay.published})")


def worker_status(as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")) -> None:
    """Show the queue state: backlog, pending, dead letters, outbox."""
    from .. import db
    from ..config import get_settings as _settings

    cfg = _settings()
    payload: dict = {}
    try:
        with db.connection() as conn:
            payload["incidents"] = dict(db.fetch_one(
                conn,
                "SELECT count(*) FILTER (WHERE status NOT IN ('RESOLVED','CLOSED')) AS open, "
                "       count(*) AS total FROM incidents",
            ))
            payload["outbox"] = dict(db.fetch_one(
                conn,
                "SELECT count(*) FILTER (WHERE published_at IS NULL) AS unpublished, "
                "       count(*) AS total FROM outbox",
            ))
            payload["processed_events"] = dict(db.fetch_one(
                conn, "SELECT count(*) AS total FROM processed_events",
            ))
            payload["dead_letters"] = dict(db.fetch_one(
                conn, "SELECT count(*) AS total FROM dead_letters",
            ))
    except Exception as exc:
        payload["error"] = str(exc)

    try:
        from .. import bus

        payload["stream"] = {
            "name": cfg.job_stream,
            "length": bus.stream_length(cfg.job_stream, cfg),
            "pending": bus.pending_count(cfg.job_stream, cfg.consumer_group, cfg),
        }
    except Exception as exc:
        payload["stream"] = {"error": str(exc)}

    if as_json:
        render.emit(payload, True)
        return

    render.banner("NEXUS // QUEUE STATUS")
    incidents = payload.get("incidents", {})
    outbox = payload.get("outbox", {})
    stream = payload.get("stream", {})
    render.note(f"INCIDENTS:      {incidents.get('open', '?')} open / {incidents.get('total', '?')} total")
    render.note(f"OUTBOX:         {outbox.get('unpublished', '?')} unpublished / {outbox.get('total', '?')} total")
    render.note(f"STREAM:         {stream.get('length', '?')} messages, {stream.get('pending', '?')} pending")
    render.note(f"PROCESSED:      {payload.get('processed_events', {}).get('total', '?')}")
    render.note(f"DEAD LETTERS:   {payload.get('dead_letters', {}).get('total', '?')}")


# ---------------------------------------------------------------------------
# actions
# ---------------------------------------------------------------------------

def actions_list(
    incident_id: Optional[str] = typer.Option(None, "--incident", help="Filter by incident."),
    status: Optional[str] = typer.Option(None, "--status", help="Filter by status."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """List the proposed and executed actions."""
    from ..cli.client import NexusClient

    with NexusClient() as client:
        try:
            res = client.actions(incident_id=incident_id, status=status)
        except Exception as exc:
            render.fail(str(exc))
            return

    actions = res.get("data") or []
    if as_json:
        render.emit(actions, True)
        return

    render.banner(f"NEXUS // ACTION LEDGER ({len(actions)} RECORDS)")
    if not actions:
        render.note("[NO ACTIONS]")
        return

    rows = []
    for action in actions:
        rows.append([
            action["action_id"][:12],
            action["incident_id"],
            action["action_name"],
            action["status"],
            action.get("approved_by") or "-",
        ])
    render.table(["ACTION", "INCIDENT", "ACTION NAME", "STATUS", "APPROVED BY"], rows)


def actions_show(
    action_id: str = typer.Argument(..., help="Action identifier."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Show one action and its audit trail."""
    from ..cli.client import NexusClient

    with NexusClient() as client:
        try:
            action = client.action(action_id)["data"]
            audit = client.action_audit(action_id).get("data") or []
        except Exception as exc:
            render.fail(str(exc))
            return

    if as_json:
        render.emit({"action": action, "audit": audit}, True)
        return

    render.banner(f"NEXUS // ACTION {action_id[:16]}")
    render.note(f"INCIDENT:      {action['incident_id']}")
    render.note(f"ACTION:        {action['action_name']}")
    render.note(f"STATUS:        {action['status']}")
    render.note(f"PARAMETERS:    {json.dumps(action.get('parameters') or {})}")
    render.note(f"PROPOSED BY:   {action.get('proposed_by') or '-'}")
    render.note(f"APPROVED BY:   {action.get('approved_by') or '-'}")
    render.note(f"EXECUTED AT:   {action.get('executed_at') or '-'}")
    render.note(f"VERIFIED AT:   {action.get('verified_at') or '-'}")

    if audit:
        render.section("AUDIT TRAIL")
        for entry in audit:
            render.note(f"  {entry.get('created_at')}  {entry.get('actor')}  {entry.get('action')}")


def actions_approve(
    action_id: str = typer.Argument(..., help="Action identifier."),
    reason: str = typer.Option("", "--reason", help="Why this is being approved."),
) -> None:
    """Approve a proposed action."""
    from ..cli.client import NexusClient

    with NexusClient() as client:
        try:
            client.approve_action(action_id, reason)
        except Exception as exc:
            render.fail(str(exc))
            return

    render.ok(f"approved {action_id[:16]}")


def actions_reject(
    action_id: str = typer.Argument(..., help="Action identifier."),
    reason: str = typer.Option("", "--reason", help="Why this is being rejected."),
) -> None:
    """Reject a proposed action."""
    from ..cli.client import NexusClient

    with NexusClient() as client:
        try:
            client.reject_action(action_id, reason)
        except Exception as exc:
            render.fail(str(exc))
            return

    render.ok(f"rejected {action_id[:16]}")


def actions_execute(
    action_id: str = typer.Argument(..., help="Action identifier."),
) -> None:
    """Execute an approved action. At most once."""
    from ..cli.client import NexusClient

    with NexusClient() as client:
        try:
            result = client.execute_action(action_id)
        except Exception as exc:
            render.fail(str(exc))
            return

    data = result.get("data") or {}
    render.banner("NEXUS // ACTION EXECUTED")
    render.note(f"STATUS:  {data.get('status')}")
    outcome = data.get("outcome") or {}
    render.note(f"DETAIL:  {json.dumps(outcome, default=str)[:400]}")


def actions_verify(
    action_id: str = typer.Argument(..., help="Action identifier."),
    tolerance: float = typer.Option(0.25, "--tolerance", help="Allowed deviation from the baseline."),
    wait_seconds: int = typer.Option(45, "--wait", help="How long to wait for recovery."),
) -> None:
    """Verify, independently, that the remediation worked."""
    from ..cli.client import NexusClient

    with NexusClient() as client:
        try:
            result = client.verify_action(action_id, tolerance=tolerance, wait_seconds=wait_seconds)
        except Exception as exc:
            render.fail(str(exc))
            return

    _render_verification(result.get("data") or {})


def incidents_verify(
    incident_id: str = typer.Argument(..., help="Incident identifier."),
    tolerance: float = typer.Option(0.25, "--tolerance", help="Allowed deviation from the baseline."),
    wait_seconds: int = typer.Option(45, "--wait", help="How long to wait for recovery."),
) -> None:
    """Verify that an incident has recovered, by reading the component directly."""
    from ..cli.client import NexusClient

    with NexusClient() as client:
        try:
            result = client.verify_incident(
                incident_id, tolerance=tolerance, wait_seconds=wait_seconds
            )
        except Exception as exc:
            render.fail(str(exc))
            return

    _render_verification(result.get("data") or {})


def _render_verification(data: dict[str, Any]) -> None:
    render.banner("NEXUS // INDEPENDENT VERIFICATION")
    render.note(f"OUTCOME:  {str(data.get('outcome', 'unknown')).upper()}")
    render.note(f"SERVICE:  {data.get('service') or '-'}")
    render.note(f"DETAIL:   {data.get('detail') or ''}")
    for check in data.get("checks") or []:
        mark = "PASS" if check.get("passed") else "FAIL"
        render.note(
            f"  [{mark}] {check.get('name')}  observed={check.get('observed')} "
            f"expected={check.get('expected')}"
        )


# ---------------------------------------------------------------------------
# chaos
# ---------------------------------------------------------------------------

def chaos_list(as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")) -> None:
    """List the reliability scenarios in the catalogue."""
    from .. import chaos

    scenarios = chaos.list_scenarios()
    if as_json:
        render.emit(scenarios, True)
        return

    render.banner("NEXUS // CHAOS SCENARIO CATALOGUE")
    rows = [[s["id"], s["layer"], s["description"]] for s in scenarios]
    render.table(["SCENARIO", "LAYER", "WHAT IT BREAKS"], rows)
    render.note("")
    render.note("Run one with:  nexus chaos test <scenario>")


def chaos_test(
    scenario: Optional[str] = typer.Option(None, "--scenario", help="Scenario id."),
    suite: Optional[str] = typer.Option(None, "--suite", help="Run a whole suite."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Inject a failure and report what the system did about it.

    These are demonstrations, not assertions: the scenario breaks something
    and then measures the outcome.
    """
    from .. import chaos

    if suite:
        if suite != "reliability":
            render.fail(f"unknown suite '{suite}'. Known: reliability")
        reports = []
        for scenario_id in chaos.SCENARIOS:
            render.banner(f"NEXUS // CHAOS: {scenario_id}", "injecting the failure")
            report = chaos.run(scenario_id)
            _render_chaos_report(report)
            reports.append(report)

        passed = sum(1 for r in reports if r.get("passed"))
        render.banner(f"NEXUS // CHAOS SUITE 'reliability'",
                      f"{passed}/{len(reports)} scenario(s) passed")
        if as_json:
            render.emit(reports, True)
        return

    if not scenario:
        render.fail("specify a scenario with --scenario, or a suite with --suite")
        return

    try:
        report = chaos.run(scenario)
    except KeyError as exc:
        render.fail(str(exc))
        return

    if as_json:
        render.emit(report, True)
        return

    _render_chaos_report(report)


def _render_chaos_report(report: dict[str, Any]) -> None:
    render.banner(f"NEXUS // CHAOS: {report.get('scenario', 'unknown')}",
                  report.get("injected", ""))
    if report.get("error"):
        render.note(f"[ERROR] {report['error']}")
        return

    for check in report.get("checks", []):
        mark = "PASS" if check["passed"] else "FAIL"
        render.note(f"  [{mark}] {check['name']}  observed={check['observed']} "
                    f"expected={check['expected']}")

    verdict = "PASSED" if report.get("passed") else "FAILED"
    render.note("")
    render.note(f"  RESULT: {verdict}  ({report.get('duration_seconds', '?')}s)")


# ---------------------------------------------------------------------------
# fault catalogue
# ---------------------------------------------------------------------------

def chaos_catalog(as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")) -> None:
    """List the fault catalogue with its expected outcomes."""
    from .. import faults

    scenarios = faults.load_catalogue()
    if as_json:
        render.emit([s.as_dict() for s in scenarios], True)
        return

    render.banner(f"NEXUS // FAULT CATALOGUE ({len(scenarios)} SCENARIOS)")
    rows = []
    for scenario in scenarios:
        rows.append([
            scenario.id,
            scenario.layer,
            scenario.expected_root_cause or "-",
            ", ".join(scenario.not_root_cause) or "-",
        ])
    render.table(["SCENARIO", "LAYER", "EXPECTED CAUSE", "MUST NOT BLAME"], rows)


def chaos_inject(
    scenario_id: str = typer.Argument(..., help="Scenario id from the catalogue."),
    revert: bool = typer.Option(False, "--revert", help="Undo the fault instead of injecting it."),
) -> None:
    """Inject a fault from the catalogue, or undo one."""
    from .. import faults

    try:
        scenario = faults.get_scenario(scenario_id)
    except KeyError as exc:
        render.fail(str(exc))
        return

    if revert:
        outcome = faults.revert(scenario)
        render.banner(f"NEXUS // REVERTING {scenario.id}")
    else:
        outcome = faults.inject(scenario)
        render.banner(f"NEXUS // INJECTING {scenario.id}", scenario.description.strip())

    render.note(f"OK: {outcome.get('ok')}")
    render.note(f"DETAIL: {json.dumps(outcome, default=str)[:400]}")
    if not outcome.get("ok"):
        raise SystemExit(1)


def chaos_test(
    scenario: Optional[str] = typer.Option(None, "--scenario", help="Scenario id."),
    suite: Optional[str] = typer.Option(None, "--suite", help="Run a whole suite."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Inject a failure and report what the system did about it.

    These are demonstrations, not assertions: each scenario injects a
    failure and then measures the outcome against the scenario's
    machine-checkable assertions.
    """
    from .. import faults

    if suite:
        reports = faults.run_suite()
        if as_json:
            render.emit(reports, True)
            return
        for report in reports:
            _render_chaos_report(report)
        passed = sum(1 for r in reports if r.get("passed"))
        render.banner(f"NEXUS // FAULT SUITE", f"{passed}/{len(reports)} scenario(s) passed")
        return

    if not scenario:
        render.fail("specify a scenario with --scenario, or a suite with --suite")
        return

    try:
        target = faults.get_scenario(scenario)
    except KeyError as exc:
        render.fail(str(exc))
        return

    report = faults.run(target)
    if as_json:
        render.emit(report, True)
        return
    _render_chaos_report(report)


def _render_chaos_report(report: dict[str, Any]) -> None:
    render.banner(f"NEXUS // FAULT: {report.get('scenario', 'unknown')}",
                  report.get("injected", ""))
    if report.get("error"):
        render.note(f"[ERROR] {report['error']}")
        return

    incident = report.get("incident") or {}
    if incident:
        render.note(f"INCIDENT:       {incident.get('id')} ({incident.get('status')})")
    render.note(f"EXPECTED CAUSE: {report.get('expected_root_cause')}")

    for check in report.get("checks") or []:
        mark = "PASS" if check["passed"] else "FAIL"
        render.note(f"  [{mark}] {check['assertion']}  expected={check['expected']} "
                    f"actual={check['actual']}")

    verdict = "PASSED" if report.get("passed") else "FAILED"
    render.note("")
    render.note(f"  RESULT: {verdict}  ({report.get('duration_seconds', '?')}s)")


# ---------------------------------------------------------------------------
# benchmark
# ---------------------------------------------------------------------------

def benchmark_reliability(as_json: bool = typer.Option(False, "--json", help="Machine-readable output.")) -> None:
    """Measure the reliability properties of the running system."""
    from .. import benchmark

    report = benchmark.reliability()
    if as_json:
        render.emit(report.as_dict(), True)
        return
    print(benchmark.render_reliability(report))


def benchmark_load(
    workers: str = typer.Option("1,2,4", "--workers", help="Worker counts to compare."),
    duration: float = typer.Option(30.0, "--duration", help="Seconds of load per worker count."),
    concurrency: int = typer.Option(8, "--concurrency", help="Concurrent request drivers."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Compare one worker against two and four.

    The point is not to show that more workers are faster. It is to show
    what actually happens, including the case where a shared resource makes
    the extra workers useless.
    """
    from .. import benchmark

    counts = [int(part) for part in workers.split(",") if part.strip().isdigit()]
    results = benchmark.load(counts, duration=duration, concurrency=concurrency)
    if as_json:
        render.emit([r.as_dict() for r in results], True)
        return
    print(benchmark.render_load(results))


# ---------------------------------------------------------------------------
# knowledge
# ---------------------------------------------------------------------------

def knowledge_search(
    query: str = typer.Argument(..., help="What to search for."),
    top_k: int = typer.Option(5, "--top-k", help="How many documents to return."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Search the runbook and postmortem knowledge base."""
    from .. import knowledge

    documents = knowledge.search(query, top_k=top_k)
    if as_json:
        render.emit(documents, True)
        return

    render.banner("NEXUS // KNOWLEDGE BASE", f'query: "{query}"')
    if not documents:
        render.note("[NO DOCUMENTS MATCHED]")
        return

    for document in documents:
        render.section(f"{document['title']}")
        render.note(f"  type: {document['doc_type']}   path: {document['path']}")
        render.note(f"  {knowledge.excerpt(document, 400)}")


# ---------------------------------------------------------------------------
# traces
# ---------------------------------------------------------------------------

def traces(
    trace_id: str = typer.Argument(..., help="Trace id (32 hex characters)."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Show the request path for one trace.

    This is the request-level attribution view: which services handled the
    request, in what order, how long each hop took, and what was logged.
    """
    from ..trace import parse_traceparent

    parsed = parse_traceparent(f"00-{trace_id}-0000000000000001-01")
    if not parsed:
        render.fail(f"'{trace_id}' is not a valid trace id")
        return

    import httpx

    base = get_api_url()
    try:
        response = httpx.get(f"{base}/api/ingest/traces/{trace_id}", timeout=15)
        payload = response.json()
    except httpx.HTTPError as exc:
        render.fail(f"cannot reach the NEXUS API at {base} ({exc})")
        return

    spans = payload.get("spans") or []
    events = payload.get("events") or []

    if as_json:
        render.emit(payload, True)
        return

    render.banner(f"NEXUS // REQUEST TRACE {trace_id}")
    render.note(f"SPANS:       {len(spans)}")
    render.note(f"LOG EVENTS:  {len(events)}")

    if not spans:
        render.note("[NO SPANS RECORDED FOR THIS TRACE]")
        render.note("The request may not have reached an instrumented service,")
        render.note("or the exporter may have dropped the spans.")
        return

    render.section("SPAN TREE (in start order)")
    by_id = {s["span_id"]: s for s in spans}
    for span in spans:
        parent = span.get("parent_span_id")
        depth = 0
        cursor = parent
        seen = set()
        while cursor and cursor in by_id and cursor not in seen:
            seen.add(cursor)
            depth += 1
            cursor = by_id[cursor].get("parent_span_id")
        indent = "   " + "  " * depth
        duration = span.get("duration_ms")
        duration_text = f"{duration:.1f}ms" if duration is not None else "-"
        status = span.get("status_code") or "?"
        render.note(
            f"{indent}{span['service']:<20} {span['name']:<34} "
            f"{duration_text:>10}  [{status}]"
        )

    if events:
        render.section("LOG EVENTS")
        for event in events[:40]:
            render.note(
                f"   {event.get('ts')}  {str(event.get('level')):<5} "
                f"{event.get('service'):<20} {event.get('event_code') or '-'}"
            )


# ---------------------------------------------------------------------------
# onboard
# ---------------------------------------------------------------------------

def onboard(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to nexus.config.json."),
    topology: Optional[str] = typer.Option(None, "--topology", help="Topology provider: registry | otel | yaml | config."),
    yaml_file: Optional[Path] = typer.Option(None, "--yaml", help="YAML/JSON topology file."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Onboard a pipeline: discover its topology and report it."""
    from ..topology import RegistryTopology, StaticTopology, YAMLTopology, topology_from_config
    from ..topology.provider import OTelTopology

    if yaml_file is not None:
        provider = YAMLTopology(yaml_file)
    elif config is not None:
        provider = topology_from_config(config)
    elif topology == "otel":
        provider = OTelTopology()
    else:
        provider = RegistryTopology()

    topo = provider.get_topology()
    services = provider.get_services()

    if as_json:
        render.emit({"provenance": provider.provenance, "topology": topo,
                     "services": [s.id for s in services]}, True)
        return

    render.banner("NEXUS // ONBOARD", "provider: " + provider.provenance)
    render.note("SERVICES: " + str(len(services)))
    render.note("EDGES:    " + str(sum(len(v) for v in topo.values())))
    render.section("TOPOLOGY")
    for node in sorted(topo):
        deps = topo[node]
        render.note("  " + node + " -> " + (", ".join(deps) if deps else "(none)"))
    render.note("")
    render.note("The reasoning layer (nexus_core.engine.diagnose) is unchanged.")
    render.note("Point the monitor and the worker at this stack to complete onboarding.")
