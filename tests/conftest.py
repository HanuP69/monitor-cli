"""Shared fixtures for the NEXUS characterisation suite.

The baseline agent-engine lives in a hyphenated directory (`agent-engine`), so
it is not importable as a package. We add it to `sys.path` here, exactly the
way the baseline `main.py` was executed (`cd agent-engine && python main.py`).

Only numpy / pydantic are required. `agent-engine.rag` deliberately cannot be
imported here: it needs `qdrant_client`, which is the point of
`test_repo_inventory.py::test_agent_engine_requires_qdrant_to_import`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_ENGINE = REPO_ROOT / "agent-engine"

if str(AGENT_ENGINE) not in sys.path:
    sys.path.insert(0, str(AGENT_ENGINE))


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="session")
def datasets_dir(repo_root: Path) -> Path:
    return repo_root / "datasets"


def _load(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture(scope="session")
def benchmark_datasets(datasets_dir: Path) -> dict:
    """The three JSON benchmark files, keyed by filename stem."""
    return {
        "benchmark_gaia": _load(datasets_dir / "benchmark_gaia.json"),
        "benchmark_rcaeval": _load(datasets_dir / "benchmark_rcaeval.json"),
        "benchmark_real_traces": _load(datasets_dir / "benchmark_real_traces.json"),
    }
