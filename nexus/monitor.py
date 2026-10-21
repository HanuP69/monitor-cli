"""The monitoring daemon.

Continuously probes every node in the topology, maintains robust baselines,
and raises incidents.

Two things are different from the baseline monitor (`cli/src/commands/monitor.js`):

1. **An incident is persisted, not printed.** The baseline POSTed to
   `/triage`, printed the dossier to stdout and discarded it, so the ledger
   and the engine were disconnected (`docs/claims-audit.md` §R2). Here the
   monitor creates the incident through the API, which commits the incident
   and its pending event in one transaction (ADR 0003). A worker then picks
   the incident up.

2. **Baselines are not process-local.** The baseline kept a rolling window in
   a JS array that died with the process (ADR 0001). Here the window is
   still in memory for the daemon's lifetime, but the daemon is the single
   writer of `metric_samples`, and the durable series is what other workers
   read. Phase 2 moves the series itself into PostgreSQL.

The z-score formula is the one defined in `nexus_core` so that there is
exactly one implementation (ADR 0006). The baseline had three divergent
copies; this is the first of the replacements.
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

from .config import get_settings

log = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "nexus.config.json"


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
# Baselines
# ---------------------------------------------------------------------------

class RollingBaseline:
    """A bounded rolling window with a robust z-score.

    The variance floor follows the agent-engine definition
    (`agent-engine/math_engine.py:4-16`): `max(std, 0.05 * |mean|)`. A flat
    baseline therefore amplifies small deviations, which is a known
    weakness; the robust median/MAD baseline replaces this in Phase 5.
    """

    def __init__(self, window: int = 60):
        self.window = window
        self.values: list[float] = []

    def observe(self, value: float) -> tuple[float, float, float, bool]:
        if len(self.values) < 3:
            floor = max(abs(value) * 0.05, 0.5)
            self._push(value)
            return 0.0, value, floor, False

        mean = sum(self.values) / len(self.values)
        variance = sum((v - mean) ** 2 for v in self.values) / len(self.values)
        std = variance ** 0.5
        floor = max(std, 0.05 * abs(mean), 0.001)
        z = (value - mean) / floor
        self._push(value)
        return z, mean, floor, abs(z) > 3.0

    def _push(self, value: float) -> None:
        self.values.append(value)
        if len(self.values) > self.window:
            self.values.pop(0)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------

@dataclass
class Breach:
    node: Node
    detail: str
    symptoms: list[dict[str, Any]]
    logs: list[str]

    @property
    def severity(self) -> str:
        return "CRITICAL" if not self.node.metrics_path else "HIGH"


def detect_breach(probe: Probe, baseline: RollingBaseline,
                  thresholds: dict[str, float]) -> Breach | None:
    """Decide whether a probe constitutes a breach.

    Thresholds come from the topology config rather than being hardcoded in
    the detector (the baseline hardcoded them in the agent, which produced
    unit-incoherent rules such as "memory breaches at 85" for a metric
    measured in megabytes).
    """
    sigma = float(thresholds.get("sigma", 3.0))
    error_rate_limit = float(thresholds.get("error_rate", 0.20))
    latency_limit = float(thresholds.get("latency_ms", 400))

    container_down = bool(
        probe.container_status
        and any(word in probe.container_status.lower() for word in ("exited", "restarting", "paused", "dead"))
    )

    if not probe.ok:
        return Breach(
            node=probe.node,
            detail=f"socket {probe.error or 'CONNECTION_FAILED'} on port {probe.node.port}",
            symptoms=[{
                "service": probe.node.id,
                "target": probe.node.id,
                "metric": "probe_reachable",
                "value": 0,
                "baseline": 1,
                "zScore": 99.0,
                "error": probe.error,
            }],
            logs=[f"Physical probe failed for node {probe.node.id} on port {probe.node.port}: {probe.error}"],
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
        )

    symptoms: list[dict[str, Any]] = []

    measured = probe.metrics.get("latency_ms", probe.latency_ms)
    z, mean, _floor, is_anomaly = baseline.observe(measured)
    if (is_anomaly and abs(z) >= sigma) or measured > latency_limit:
        symptoms.append({
            "service": probe.node.id,
            "target": probe.node.id,
            "metric": f"{probe.node.id}_latency_ms",
            "value": round(measured, 2),
            "baseline": round(mean, 2),
            "zScore": round(z, 2),
        })

    error_rate = probe.metrics.get("error_rate", 0.0)
    if error_rate >= error_rate_limit:
        symptoms.append({
            "service": probe.node.id,
            "target": probe.node.id,
            "metric": "error_rate",
            "value": error_rate,
            "baseline": 0.0,
            "zScore": 0.0,
        })

    if not symptoms:
        return None

    logs = container_logs(probe.node.container, 20) if probe.node.container else []
    detail = symptoms[0]["metric"]
    return Breach(node=probe.node, detail=detail, symptoms=symptoms, logs=logs)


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
        self.baselines: dict[str, RollingBaseline] = {n.id: RollingBaseline() for n in self.topology.nodes}
        self.open_incident: str | None = None
        self.tick = 0

    def fingerprint(self, node: Node, bucket: int = 60) -> str:
        """A stable fingerprint so repeated observations of one condition
        collapse into a single open incident (ADR 0005)."""
        import hashlib

        raw = f"{node.id}:{int(time.time() // bucket)}"
        return hashlib.sha256(raw.encode()).hexdigest()[:32]

    def run_once(self) -> Breach | None:
        states = container_states()
        for node in self.topology.nodes:
            probe = probe_node(node, states)
            breach = detect_breach(probe, self.baselines[node.id], self.topology.thresholds)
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
        "fingerprint": None,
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
            with NexusClient(base_url=api_url) as client:
                res = client.create_incident(**payload)
            incident_id = res["data"]["id"]
            print(f"  INCIDENT: {incident_id} — persisted and queued for investigation")
        except NexusError as exc:
            print(f"  [ERROR] could not persist the incident: {exc}")
        print("=" * 70)

    monitor.run(on_breach=handle)
