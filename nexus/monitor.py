"""The monitoring daemon.

Continuously probes every node in the topology, maintains robust baselines,
and raises incidents.

Three things are different from the baseline monitor
(`cli/src/commands/monitor.js`), and each one closes a defect recorded in
`docs/claims-audit.md`:

1. **An incident is persisted, not printed.** The baseline POSTed to
   `/triage`, printed the dossier to stdout and discarded it, so the ledger
   and the engine were disconnected (§R2). Here the monitor creates the
   incident through the API, which commits the incident and its pending
   event in one transaction (ADR 0003).

2. **The baseline is durable and comes from one implementation.** The
   baseline kept a rolling window in a JS array that died with the process,
   and the z-score was computed three different ways across the codebase
   (§A4, and the divergence test in `tests/test_known_defects.py`). Here the
   baseline is seeded from the durable `metric_samples` series at startup
   and updated by `nexus_core.anomaly.AnomalyDetector` — one implementation,
   robust statistics, and a baseline that survives a restart (ADR 0001).

3. **A z-score alone is never an anomaly.** On a flat signal the dispersion
   is zero, so the legacy engine turned a 30 % deviation on a flat baseline
   of 10 into z = 6.0 and called it a 6-sigma anomaly. The detector here
   requires a material absolute deviation as well.

The monitor is the **only** detector. The workload fixtures push the durable
metric series; the monitor scrapes `/metrics` for the instantaneous value,
scores it, and raises incidents. Exactly one writer per table.
"""

from __future__ import annotations

import json
import logging
import socket
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from nexus_core.anomaly import AnomalyDetector

from .config import get_settings

log = logging.getLogger(__name__)

def _default_config_path() -> Path:
    """Where the topology manifest is.

    The monitor may run from the repository, from an installed package, or
    from a container with the manifest mounted elsewhere, so the lookup
    checks the environment first and then the plausible locations.
    """
    import os

    override = os.environ.get("NEXUS_MONITOR_CONFIG")
    candidates = []
    if override:
        candidates.append(Path(override))
    candidates.append(Path(__file__).resolve().parent.parent / "nexus.config.json")
    candidates.append(Path.cwd() / "nexus.config.json")

    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[-1]


DEFAULT_CONFIG_PATH = _default_config_path()


# ---------------------------------------------------------------------------
# Topology
# ---------------------------------------------------------------------------

@dataclass
class Node:
    id: str
    type: str = "service"
    protocol: str = "http"
    host: str = "127.0.0.1"
    port: int = 0
    metrics_path: str | None = None
    container: str | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Node":
        return cls(
            id=raw["id"],
            type=raw.get("type", "service"),
            protocol=raw.get("protocol", "http"),
            host=raw.get("host", "127.0.0.1"),
            port=int(raw.get("port", 0)),
            metrics_path=raw.get("metrics_path"),
            container=raw.get("container"),
        )


@dataclass
class Topology:
    nodes: list[Node] = field(default_factory=list)
    edges: list[tuple[str, str]] = field(default_factory=list)
    thresholds: dict[str, float] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | None = None) -> "Topology":
        path = path or DEFAULT_CONFIG_PATH
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            nodes=[Node.from_dict(n) for n in raw.get("nodes", [])],
            edges=[(e["from"], e["to"]) for e in raw.get("topology", [])],
            thresholds=raw.get("thresholds", {}),
        )

    def adjacency(self) -> dict[str, list[str]]:
        graph: dict[str, list[str]] = {n.id: [] for n in self.nodes}
        for src, dst in self.edges:
            graph.setdefault(src, []).append(dst)
        return graph


# ---------------------------------------------------------------------------
# Probing
# ---------------------------------------------------------------------------

@dataclass
class Probe:
    node: Node
    ok: bool
    latency_ms: float
    error: str | None = None
    metrics: dict[str, float] = field(default_factory=dict)
    container_status: str | None = None


def probe_tcp(host: str, port: int, timeout_ms: int = 500) -> tuple[bool, float, str | None]:
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout_ms / 1000):
            elapsed = (time.perf_counter() - start) * 1000
            return True, elapsed, None
    except socket.timeout:
        return False, (time.perf_counter() - start) * 1000, "ETIMEDOUT"
    except OSError as exc:
        return False, (time.perf_counter() - start) * 1000, getattr(exc, "strerror", None) or str(exc)


def fetch_metrics(url: str, timeout_ms: int = 400) -> dict[str, float]:
    try:
        response = httpx.get(url, timeout=timeout_ms / 1000)
        if response.status_code != 200:
            return {}
        payload = response.json()
        metrics = payload.get("metrics", payload)
        return {k: float(v) for k, v in metrics.items() if isinstance(v, (int, float))}
    except (httpx.HTTPError, ValueError):
        return {}


def container_states() -> dict[str, str]:
    try:
        result = subprocess.run(
            ["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Status}}"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    states = {}
    for line in result.stdout.splitlines():
        if "\t" in line:
            name, _, status = line.partition("\t")
            states[name.strip()] = status.strip()
    return states


def container_logs(name: str, tail: int = 20) -> list[str]:
    try:
        result = subprocess.run(
            ["docker", "logs", "--tail", str(tail), name],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.strip() for line in (result.stdout + result.stderr).splitlines() if line.strip()]


def probe_node(node: Node, states: dict[str, str]) -> Probe:
    ok, latency, error = probe_tcp(node.host, node.port)
    metrics: dict[str, float] = {}
    if ok and node.metrics_path:
        metrics = fetch_metrics(f"http://{node.host}:{node.port}{node.metrics_path}")
    return Probe(
        node=node,
        ok=ok,
        latency_ms=latency,
        error=error,
        metrics=metrics,
        container_status=states.get(node.container) if node.container else None,
    )


# ---------------------------------------------------------------------------
# Durable baselines
# ---------------------------------------------------------------------------

def load_baseline_series(service: str, metric: str, limit: int = 60) -> list[float]:
    """The durable baseline for one metric, read from `metric_samples`.

    This is what makes a baseline survive a restart. The series is written
    by the workload fixtures; the monitor reads it at startup and seeds its
    detector with it.
    """
    try:
        from . import db

        with db.connection() as conn:
            rows = db.fetch_all(
                conn,
                "SELECT p50, mean FROM metric_samples "
                "WHERE service = %s AND metric = %s ORDER BY bucket DESC LIMIT %s",
                (service, metric, limit),
            )
    except Exception as exc:
        log.debug("could not load the baseline for %s/%s: %s", service, metric, exc)
        return []

    series = []
    for row in reversed(rows):
        value = row.get("p50")
        if value is None:
            value = row.get("mean")
        if value is not None:
            series.append(float(value))
    return series


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------

@dataclass
class Breach:
    node: Node
    detail: str
    symptoms: list[dict[str, Any]]
    logs: list[str]
    severity: str = "HIGH"


class Detector:
    """One detector per (service, metric), seeded from the durable series."""

    def __init__(self, thresholds: dict[str, float]):
        self.thresholds = thresholds
        self.sigma = float(thresholds.get("sigma", 3.0))
        self.min_samples = int(thresholds.get("min_samples", 5))
        self.min_abs = float(thresholds.get("min_abs_deviation", 0.0))
        self.window = int(thresholds.get("baseline_window", 60))
        self.detectors: dict[tuple[str, str], AnomalyDetector] = {}
        self.seeded: set[tuple[str, str]] = set()

    def _detector(self, service: str, metric: str) -> AnomalyDetector:
        key = (service, metric)
        if key not in self.detectors:
            self.detectors[key] = AnomalyDetector(
                sigma_threshold=self.sigma,
                min_samples=self.min_samples,
                min_abs_deviation=self.min_abs,
                window=self.window,
            )
            series = load_baseline_series(service, metric, self.window)
            for value in series:
                self.detectors[key].robust.observe(value)
            self.seeded.add(key)
        return self.detectors[key]

    def observe(self, service: str, metric: str, value: float):
        return self._detector(service, metric).observe(value)


def detect_breach(probe: Probe, detector: Detector,
                  thresholds: dict[str, float]) -> Breach | None:
    """Decide whether a probe constitutes a breach.

    Thresholds come from the topology manifest rather than being hardcoded
    in the detector. The legacy engine hardcoded them in the agent, which
    produced unit-incoherent rules such as "memory breaches at 85" for a
    metric measured in megabytes.
    """
    error_rate_limit = float(thresholds.get("error_rate", 0.20))
    latency_limit = float(thresholds.get("latency_ms", 400))

    container_down = bool(
        probe.container_status
        and any(word in probe.container_status.lower()
                for word in ("exited", "restarting", "paused", "dead"))
    )

    if not probe.ok:
        return Breach(
            node=probe.node,
            detail=f"socket {probe.error or 'CONNECTION_FAILED'} on port {probe.node.port}",
            symptoms=[{
                "service": probe.node.id,
                "target": probe.node.id,
                "kind": "container",
                "metric": "probe_reachable",
                "value": 0,
                "baseline": 1,
                "zScore": 0.0,
                "error": probe.error,
                "reason": f"the component did not answer on port {probe.node.port}",
            }],
            logs=[f"Physical probe failed for node {probe.node.id} on port "
                  f"{probe.node.port}: {probe.error}"],
            severity="CRITICAL",
        )

    if container_down:
        return Breach(
            node=probe.node,
            detail=f"container {probe.node.container} state: {probe.container_status}",
            symptoms=[{
                "service": probe.node.id,
                "target": probe.node.id,
                "metric": "container_state",
                "value": probe.container_status,
                "container": probe.node.container,
            }],
            logs=container_logs(probe.node.container, 20) if probe.node.container else [],
            severity="CRITICAL",
        )

    symptoms: list[dict[str, Any]] = []

    for metric_name, value in probe.metrics.items():
        verdict = detector.observe(probe.node.id, metric_name, value)
        if not verdict.is_anomaly:
            continue
        symptoms.append({
            "service": probe.node.id,
            "target": probe.node.id,
            "metric": metric_name,
            "value": round(value, 4),
            "baseline": round(verdict.baseline, 4),
            "zScore": round(verdict.z, 4),
            "direction": verdict.direction,
            "reason": verdict.reason,
        })

    # The edge's own latency is always worth watching, even when the
    # service-side metrics are healthy.
    measured = probe.metrics.get("latency_ms", probe.latency_ms)
    if measured > latency_limit:
        symptoms.append({
            "service": probe.node.id,
            "target": probe.node.id,
            "metric": f"{probe.node.id}_probe_latency_ms",
            "value": round(measured, 4),
            "baseline": 0.0,
            "zScore": 0.0,
            "reason": f"probe latency {measured:.1f}ms exceeds the {latency_limit}ms limit",
        })

    if not symptoms:
        return None

    logs = container_logs(probe.node.container, 20) if probe.node.container else []
    severity = "CRITICAL" if any(
        s.get("metric") == "error_rate" and (s.get("value") or 0) >= error_rate_limit * 2
        for s in symptoms
    ) else "HIGH"

    return Breach(
        node=probe.node,
        detail=symptoms[0].get("reason") or symptoms[0]["metric"],
        symptoms=symptoms,
        logs=logs,
        severity=severity,
    )


# ---------------------------------------------------------------------------
# Daemon
# ---------------------------------------------------------------------------

class Monitor:
    """The monitoring loop."""

    def __init__(self, config_path: Path | None = None, interval_ms: int = 1500,
                 max_ticks: int | None = None):
        self.topology = Topology.load(config_path)
        self.interval_ms = interval_ms
        self.max_ticks = max_ticks
        self.detector = Detector(self.topology.thresholds)
        self.tick = 0

    def run_once(self) -> Breach | None:
        states = container_states()
        for node in self.topology.nodes:
            probe = probe_node(node, states)
            breach = detect_breach(probe, self.detector, self.topology.thresholds)
            if breach:
                return breach
        return None

    def run(self, on_breach=None) -> None:
        print("=" * 70)
        print("  NEXUS // MONITOR DAEMON")
        print("=" * 70)
        print(f"  NODES:          {len(self.topology.nodes)}")
        print(f"  EDGES:          {len(self.topology.edges)}")
        print(f"  INTERVAL:       {self.interval_ms} ms")
        print(f"  THRESHOLDS:     {self.topology.thresholds}")
        print(f"  BASELINE:       robust median+MAD, seeded from metric_samples")
        print("  CONTROL:        Ctrl+C to stop\n")

        while self.max_ticks is None or self.tick < self.max_ticks:
            self.tick += 1
            try:
                breach = self.run_once()
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("monitor tick failed")
                print(f"  [ERROR] monitor tick failed: {exc}")
                time.sleep(self.interval_ms / 1000)
                continue

            if breach and on_breach:
                on_breach(breach)
            elif not breach:
                print(f"  [{time.strftime('%H:%M:%S')}] all nodes nominal")

            if self.max_ticks is not None and self.tick >= self.max_ticks:
                break
            time.sleep(self.interval_ms / 1000)

        print("\n  [MONITOR SESSION CONCLUDED]\n")


def build_incident_payload(breach: Breach) -> dict[str, Any]:
    """The body for POST /api/incidents."""
    return {
        "id": f"INC-{int(time.time() * 1000) % 100000:05d}",
        "service": breach.node.id,
        "severity": breach.severity,
        "symptoms": breach.symptoms,
        "initialTimelineDetail": f"Breach detected on {breach.node.id}: {breach.detail}",
    }


def run_daemon(config_path: Path | None = None, interval_ms: int = 1500,
               max_ticks: int | None = None, api_url: str | None = None) -> None:
    """Run the daemon, creating incidents through the API."""
    from .cli.client import NexusClient, NexusError

    monitor = Monitor(config_path, interval_ms, max_ticks)

    def handle(breach: Breach) -> None:
        payload = build_incident_payload(breach)
        print("=" * 70)
        print(f"  [BREACH DETECTED] {breach.node.id}: {breach.detail}")
        print(f"  SYMPTOMS: {json.dumps(breach.symptoms, default=str)}")
        try:
            cfg = get_settings()
            cfg = get_settings()
            base_url = api_url or "http://nexus-api:8000"
            with NexusClient(base_url=base_url, session_id=cfg.service_token) as client:
                res = client.create_incident(**payload)
            incident_id = res["data"]["id"]
            print(f"  INCIDENT: {incident_id} — persisted and queued for investigation")
        except NexusError as exc:
            print(f"  [ERROR] could not persist the incident: {exc}")
        print("=" * 70)

    monitor.run(on_breach=handle)
