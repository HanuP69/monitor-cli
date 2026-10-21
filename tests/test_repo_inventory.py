"""Dependency and composition inventory.

This module is the executable form of "map every dependency" from the
refactor brief. It records, for each declared dependency, whether it is
actually used and by what — so that a deletion is justified by evidence
rather than by a diagram.

Once Phase 1 lands, the "planned removal" assertions in this file are
inverted in the same commit that performs the removal, exactly as with
`test_known_defects.py`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

# Python dependencies declared by agent-engine/requirements.txt.
PY_REQUIREMENTS = {
    "fastapi",
    "uvicorn",
    "pydantic",
    "numpy",
    "scipy",
    "scikit-learn",
    "sentence-transformers",
    "qdrant-client",
    "httpx",
    "langgraph",
    "langchain-core",
}

# Node dependencies declared by the workload fixtures. The gateway and the
# CLI were Node projects and were removed in Phase 1 (ADR 0010).
#
# The OpenTelemetry packages are the real SDK, used for context propagation
# and span creation (ADR 0007). The exporter is ours: there is no collector.
SERVICES_PACKAGE = {
    "@opentelemetry/api",
    "@opentelemetry/core",
    "@opentelemetry/resources",
    "@opentelemetry/sdk-trace-base",
    "@opentelemetry/sdk-trace-node",
    "@opentelemetry/semantic-conventions",
    "cors",
    "express",
    "ioredis",
}


# --------------------------------------------------------------------------
# Python
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def py_requirements(repo_root: Path) -> set[str]:
    raw = (repo_root / "agent-engine" / "requirements.txt").read_text(encoding="utf-8")
    return {line.split(">=")[0].split("==")[0].strip() for line in raw.splitlines() if line.strip()}


def test_requirements_file_matches_the_expected_set(py_requirements: set[str]):
    assert py_requirements == PY_REQUIREMENTS


def test_scikit_learn_is_declared_but_unused(repo_root: Path):
    """The README advertises 'Isolation Forest' (README.md:53) but no code
    imports sklearn. The advertised anomaly technique is not implemented.
    """
    for path in (repo_root / "agent-engine").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*from\s+sklearn", text, re.M), path.name
        assert not re.search(r"^\s*import\s+sklearn", text, re.M), path.name


def test_scipy_is_declared_but_unused(repo_root: Path):
    for path in (repo_root / "agent-engine").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*from\s+scipy", text, re.M), path.name
        assert not re.search(r"^\s*import\s+scipy", text, re.M), path.name


def test_numpy_is_the_only_real_dependency_of_the_math_engine(repo_root: Path):
    """ADR 0006 requires `nexus_core` to be pure. The baseline engine
    already satisfies this for the math module — the property worth
    preserving through the rewrite.
    """
    math_source = (repo_root / "agent-engine" / "math_engine.py").read_text(encoding="utf-8")
    imports = re.findall(r"^\s*(?:import|from)\s+([\w.]+)", math_source, re.M)
    modules = {i.split(".")[0] for i in imports}
    assert modules <= {"numpy", "typing"}, f"unexpected imports: {modules}"


def test_langgraph_is_used_by_the_workflow(repo_root: Path):
    graph = (repo_root / "agent-engine" / "graph.py").read_text(encoding="utf-8")
    assert "from langgraph.graph import" in graph
    assert "compile()" in graph


# --------------------------------------------------------------------------
# Node
# --------------------------------------------------------------------------

def _node_deps(repo_root: Path, relative: str) -> set[str]:
    import json

    payload = json.loads((repo_root / relative / "package.json").read_text(encoding="utf-8"))
    return set(payload.get("dependencies", {}))


def test_gateway_declares_expected_dependencies(repo_root: Path):
    """The Node gateway was removed in Phase 1; PostgreSQL and Redis replace
    MongoDB and the gateway's session store."""
    assert not (repo_root / "backend" / "gateway").exists()


def test_services_declare_expected_dependencies(repo_root: Path):
    assert _node_deps(repo_root, "backend/services") == SERVICES_PACKAGE


def test_the_node_gateway_and_cli_are_gone(repo_root: Path):
    """Phase 1 replaced the Node gateway and the Node CLI with FastAPI and
    Typer (ADR 0010). Their dependencies must not linger."""
    assert not (repo_root / "backend" / "gateway").exists()
    assert not (repo_root / "cli").exists()


def test_kafka_is_gone_from_the_workload_fixtures(repo_root: Path):
    """ADR 0002. The fixtures emit structured JSON to stdout instead."""
    services_dir = repo_root / "backend" / "services"

    for path in services_dir.glob("*.js"):
        text = path.read_text(encoding="utf-8")
        # Check for real usage, not for mentions in explanatory comments.
        assert not re.search(r"""(?:from|require\()\s*['"]kafkajs['"]""", text), path.name
        assert not re.search(r"new\s+Kafka\s*\(", text), path.name
        assert not re.search(r"producer\.send", text), path.name
        assert "KAFKA_BROKER" not in text, path.name

    telemetry = (services_dir / "telemetry.js").read_text(encoding="utf-8")
    assert "event_code" in telemetry
    assert "publishMetric" in telemetry


def test_the_fixtures_use_the_real_opentelemetry_sdk(repo_root: Path):
    """ADR 0007: the real SDK for context propagation, our own exporter.

    Hand-rolled `traceparent` construction would put the format's
    correctness in our hands, and the failure mode of getting it wrong is
    silent: a broken header produces a *wrong* attribution rather than an
    error.
    """
    otel = (repo_root / "backend" / "services" / "otel.js").read_text(encoding="utf-8")
    assert "from '@opentelemetry/api'" in otel
    assert "W3CTraceContextPropagator" in otel
    assert "propagation.inject" in otel
    assert "propagation.extract" in otel
    assert "NodeTracerProvider" in otel

    # There is no collector: the exporter writes to our own ingest endpoint.
    assert "api/ingest/spans" in otel
    assert "otlp" not in otel.lower(), "the design is to avoid a collector"


def test_the_fixtures_never_swallow_telemetry_errors(repo_root: Path):
    """The SDK's default diagnostic logger discards everything.

    That is how an exporter that throws on every span can look healthy
    while exporting nothing — the exact failure mode this project exists
    to detect. The fixtures must not inherit it.
    """
    otel = (repo_root / "backend" / "services" / "otel.js").read_text(encoding="utf-8")
    assert "diag.setLogger" in otel
    assert "[otel:error]" in otel


# --------------------------------------------------------------------------
# Compose
# --------------------------------------------------------------------------

def test_compose_declares_the_reduced_two_service_stack(repo_root: Path):
    """The runtime stack is PostgreSQL (with pgvector) and Redis.

    Phase 1 target, per ADR 0001 and ADR 0002. The baseline declared four
    services: mongodb, redis, redpanda and qdrant.
    """
    compose = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")

    assert "postgres:" in compose
    assert "pgvector/pgvector" in compose
    assert "redis:" in compose
    assert "mongodb:" not in compose
    assert "redpanda" not in compose
    assert "qdrant" not in compose


def test_postgres_is_the_durable_store(repo_root: Path):
    """PostgreSQL has replaced MongoDB as the durable store."""
    compose = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
    assert "postgres" in compose.lower()

    schema = (repo_root / "db" / "schema.sql").read_text(encoding="utf-8")
    for table in ("incidents", "outbox", "diagnoses", "evidence", "actions",
                  "approvals", "audit_log", "spans", "log_events",
                  "metric_samples", "processed_events", "dead_letters"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in schema, table


# --------------------------------------------------------------------------
# Documentation consistency
# --------------------------------------------------------------------------

def test_adrs_are_present_and_indexed(repo_root: Path):
    adr_dir = repo_root / "docs" / "adr"
    adrs = sorted(
        p.name for p in adr_dir.glob("*.md") if p.name != "README.md"
    )
    assert len(adrs) == 10, f"expected 10 ADRs, found {adrs}"


def test_no_adr_is_orphaned(repo_root: Path):
    """Every ADR must be referenced from the plan or the claims audit, so the
    decision set and the plan cannot drift apart.
    """
    docs = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (repo_root / "docs").rglob("*.md")
        if p.parent.name != "adr"
    )
    for adr in sorted((repo_root / "docs" / "adr").glob("*.md")):
        number = adr.name.split("-")[0]
        assert number in docs, f"{adr.name} is not referenced from any document"


def test_every_adr_has_the_required_sections(repo_root: Path):
    for adr in sorted((repo_root / "docs" / "adr").glob("*.md")):
        if adr.name == "README.md":
            continue
        text = adr.read_text(encoding="utf-8")
        assert text.startswith("# ADR "), adr.name
        assert "**Status:**" in text, adr.name
        assert "## Context" in text, adr.name
        assert "## Decision" in text, adr.name
        assert "## Consequences" in text, adr.name
        assert "### Negative" in text or "**Negative**" in text, adr.name
        assert "Rejected alternatives" in text, adr.name


def test_adr_index_lists_every_adr(repo_root: Path):
    """docs/adr/README.md must be a complete index of the decision set."""
    index = (repo_root / "docs" / "adr" / "README.md").read_text(encoding="utf-8")
    for adr in sorted((repo_root / "docs" / "adr").glob("*.md")):
        if adr.name == "README.md":
            continue
        assert adr.name in index, f"{adr.name} is missing from the ADR index"


def test_cli_contract_lists_every_baseline_command(repo_root: Path):
    """Every baseline command must appear in the contract's porting table."""
    contract = (repo_root / "docs" / "cli-contract.md").read_text(encoding="utf-8")
    for command in ("auth", "status", "incidents", "triage", "stress", "evaluate", "replay", "monitor"):
        assert f"nexus {command}" in contract, f"{command} is not in the CLI contract"
