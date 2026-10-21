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
from .client import NexusClient, NexusError

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


# ---------------------------------------------------------------------------
# stress
# ---------------------------------------------------------------------------

def stress(
    url: str = typer.Option("http://localhost:3001/orders", "--url", "-u", help="Target endpoint."),
    requests: int = typer.Option(300, "--requests", "-r", help="Total requests to dispatch."),
    concurrency: int = typer.Option(50, "--concurrency", "-c", help="Concurrent workers."),
    method: str = typer.Option("POST", "--method", "-m", help="HTTP method."),
    data: Optional[str] = typer.Option(None, "--data", "-d", help="Request body as JSON."),
    timeout_s: float = typer.Option(4.0, "--timeout", help="Per-request timeout in seconds."),
) -> None:
    """Generate concurrent HTTP load and report the latency distribution."""
    body = data.encode() if data else json.dumps({"amount": 120, "items": ["sku_load_1"]}).encode()
    parsed = httpx.URL(url)

    render.banner("NEXUS // CONCURRENT LOAD GENERATOR")
    render.note(f"TARGET ENDPOINT:    {url}")
    render.note(f"METHOD:             {method.upper()}")
    render.note(f"TOTAL REQUESTS:     {requests}")
    render.note(f"CONCURRENCY:        {concurrency}")

    latencies: list[float] = []
    errors: dict[str, int] = {}
    successes = 0
    failures = 0
    dispatched = 0
    lock = __import__("threading").Lock()

    def worker() -> None:
        nonlocal dispatched, successes, failures
        with httpx.Client(timeout=timeout_s) as client:
            while True:
                with lock:
                    if dispatched >= requests:
                        return
                    dispatched += 1
                started = time.perf_counter()
                try:
                    response = client.request(
                        method.upper(), str(parsed), content=body,
                        headers={"Content-Type": "application/json"},
                    )
                    elapsed = (time.perf_counter() - started) * 1000
                    with lock:
                        latencies.append(elapsed)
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


# ---------------------------------------------------------------------------
# evaluate
# ---------------------------------------------------------------------------

def evaluate(
    dataset: Optional[Path] = typer.Option(None, "--dataset", "-d", help="Labelled JSON dataset."),
    count: int = typer.Option(50, "--count", "-c", help="Records to evaluate (synthetic mode)."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Evaluate the diagnosis engine against a labelled dataset.

    The dataset's provenance is read from `datasets/MANIFEST.json` and
    printed. Label leakage is detected and reported before the numbers are
    shown.
    """
    from .. import diagnosis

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


# ---------------------------------------------------------------------------
# replay
# ---------------------------------------------------------------------------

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
