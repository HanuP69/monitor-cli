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
    "aiokafka",
    "httpx",
    "langgraph",
    "langchain-core",
}

# Node dependencies declared by the gateway and the CLI.
GATEWAY_PACKAGE = {
    "cookie-parser",
    "cors",
    "dotenv",
    "express",
    "ioredis",
    "mongoose",
}
SERVICES_PACKAGE = {"cors", "express", "ioredis", "kafkajs"}
CLI_PACKAGE = {"commander"}


# --------------------------------------------------------------------------
# Python
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def py_requirements(repo_root: Path) -> set[str]:
    raw = (repo_root / "agent-engine" / "requirements.txt").read_text(encoding="utf-8")
    return {line.split(">=")[0].split("==")[0].strip() for line in raw.splitlines() if line.strip()}


def test_requirements_file_matches_the_expected_set(py_requirements: set[str]):
    assert py_requirements == PY_REQUIREMENTS


def test_aiokafka_is_declared_but_unused(repo_root: Path):
    """Evidence for ADR 0002: Kafka is a cost with no capability."""
    for path in (repo_root / "agent-engine").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*import\s+aiokafka", text, re.M), path.name
        assert not re.search(r"^\s*from\s+aiokafka", text, re.M), path.name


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
    assert _node_deps(repo_root, "backend/gateway") == GATEWAY_PACKAGE


def test_services_declare_expected_dependencies(repo_root: Path):
    assert _node_deps(repo_root, "backend/services") == SERVICES_PACKAGE


def test_cli_declares_expected_dependencies(repo_root: Path):
    assert _node_deps(repo_root, "cli") == CLI_PACKAGE


def test_kafkajs_is_used_only_to_publish(repo_root: Path):
    """The producer exists; the consumer does not."""
    services_dir = repo_root / "backend" / "services"
    users = [p.name for p in services_dir.glob("*.js") if "kafkajs" in p.read_text(encoding="utf-8")]
    assert users == ["telemetry.js"]

    telemetry = (services_dir / "telemetry.js").read_text(encoding="utf-8")
    assert "producer.send" in telemetry
    assert "consumer" not in telemetry.lower().replace("producer", "")


def test_mongoose_is_confined_to_the_gateway(repo_root: Path):
    for path in (repo_root / "backend" / "services").glob("*.js"):
        assert "mongoose" not in path.read_text(encoding="utf-8"), path.name
    for path in (repo_root / "cli").rglob("*.js"):
        if "node_modules" in str(path):
            continue
        assert "mongoose" not in path.read_text(encoding="utf-8"), path.name


# --------------------------------------------------------------------------
# Compose
# --------------------------------------------------------------------------

def test_compose_declares_the_current_four_services(repo_root: Path):
    """Baseline compose: mongodb, redis, redpanda, qdrant.

    Phase 1 target: postgres (+pgvector), redis, and the NEXUS app
    services. Invert this assertion when the compose file is rewritten.
    """
    compose = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
    for service in ("mongodb:", "redis:", "redpanda:", "qdrant:"):
        assert service in compose
    assert "postgres:" not in compose
    assert "pgvector" not in compose


def test_postgres_is_not_yet_part_of_the_stack(repo_root: Path):
    """There is no durable relational store in the baseline."""
    compose = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
    assert "postgres" not in compose.lower()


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
