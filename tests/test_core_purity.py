"""`nexus_core` must stay pure.

ADR 0006: the diagnosis engine and the statistics it rests on must be
evaluable without infrastructure. A calibration study over thousands of
labelled scenarios has to run in CI in seconds, with no Docker, and the
engine has to be reproducible and inspectable from the CLI.

A purity rule that is only written down is a rule that gets broken. This
test walks the AST of every module in `nexus_core` and fails if it imports
anything from the outside world.

**Enforcement, not aspiration.**
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

CORE_DIR = Path(__file__).resolve().parent.parent / "nexus_core"

# The standard library, plus the two numerical libraries the engine is
# allowed to use.
ALLOWED_THIRD_PARTY = {"numpy", "scipy"}

# Anything that would make the package depend on infrastructure.
FORBIDDEN = {
    "psycopg",
    "psycopg_pool",
    "redis",
    "fastapi",
    "starlette",
    "uvicorn",
    "langgraph",
    "langchain",
    "langchain_core",
    "httpx",
    "requests",
    "aiohttp",
    "torch",
    "transformers",
    "sentence_transformers",
    "sqlalchemy",
    "typer",
    "click",
    "pydantic",
    "dotenv",
    "boto3",
    "openai",
    "anthropic",
}


def _modules() -> list[Path]:
    return sorted(CORE_DIR.glob("*.py"))


def test_core_is_not_empty():
    modules = _modules()
    assert modules, "nexus_core has no modules — the purity constraint is vacuous"


@pytest.mark.parametrize("path", _modules(), ids=lambda p: p.name)
def test_core_imports_nothing_from_the_infrastructure(path: Path):
    """No module in `nexus_core` may import an infrastructure library."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                # A relative import inside the package is fine.
                continue
            if node.module:
                imported.add(node.module.split(".")[0])

    forbidden = imported & FORBIDDEN
    assert not forbidden, f"{path.name} imports forbidden module(s): {sorted(forbidden)}"


@pytest.mark.parametrize("path", _modules(), ids=lambda p: p.name)
def test_core_only_uses_allowed_third_party(path: Path):
    """Only numpy and scipy may be imported from outside the standard library."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    stdlib = set(getattr(__import__("sys"), "stdlib_module_names", ()))
    external: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in stdlib:
                    external.add(root)
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                continue
            if node.module:
                root = node.module.split(".")[0]
                if root not in stdlib:
                    external.add(root)

    unexpected = external - ALLOWED_THIRD_PARTY
    assert not unexpected, f"{path.name} imports unexpected external module(s): {sorted(unexpected)}"


def test_core_does_not_read_the_environment():
    """A pure module must produce the same result on every machine.

    Reading configuration from the environment would make an evaluation
    depend on the machine it runs on.
    """
    for path in _modules():
        source = path.read_text(encoding="utf-8")
        assert "os.environ" not in source, f"{path.name} reads os.environ"
        assert "getenv" not in source, f"{path.name} reads the environment"


def test_core_does_not_import_the_application_package():
    """The dependency direction is strictly downward: `nexus_core` must not
    import from `nexus`."""
    for path in _modules():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] != "nexus", f"{path.name} imports nexus"
            elif isinstance(node, ast.ImportFrom):
                if node.module and not node.level:
                    assert node.module.split(".")[0] != "nexus", f"{path.name} imports nexus"
