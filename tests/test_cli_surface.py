"""The CLI surface is a contract, not an implementation detail.

`docs/cli-contract.md` specifies the operator interface. The baseline Node
CLI was removed in Phase 1 (ADR 0010); this module asserts that the Typer
CLI exposes every command the baseline exposed, plus the commands the
contract adds, and that the contract and the implementation agree.

The baseline command list is preserved here as `BASELINE_COMMANDS` so the
port's completeness stays checkable.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import typer
from typer.main import get_command

# Every command the baseline Node CLI registered in cli/bin/nexus.js.
BASELINE_COMMANDS = {
    "auth",
    "status",
    "incidents",
    "triage",
    "stress",
    "evaluate",
    "replay",
    "monitor",
}

# Baseline `auth` sub-commands.
BASELINE_AUTH_SUBCOMMANDS = {"register", "login", "logout", "whoami"}

# Baseline flags on `evaluate`.
BASELINE_EVALUATE_FLAGS = {"--dataset", "--count"}


@pytest.fixture(scope="module")
def root_command():
    """The root Click command, with the whole sub-tree attached."""
    from nexus.cli.app import app

    return get_command(app)


def _names(command) -> set[str]:
    return set(command.commands.keys())


def _opts(command) -> set[str]:
    """Every long option declared on a command."""
    return {opt for param in command.params for opt in (param.opts or []) if opt.startswith("--")}


def _sub(command, path: list[str]):
    for part in path:
        command = command.commands[part]
    return command


# ---------------------------------------------------------------------------
# Baseline parity
# ---------------------------------------------------------------------------

def test_baseline_top_level_commands_are_present(root_command):
    registered = _names(root_command)
    missing = BASELINE_COMMANDS - registered
    assert not missing, f"the Typer CLI lost baseline commands: {sorted(missing)}"


def test_baseline_auth_subcommands_are_present(root_command):
    registered = _names(_sub(root_command, ["auth"]))
    missing = BASELINE_AUTH_SUBCOMMANDS - registered
    assert not missing, f"the Typer CLI lost auth subcommands: {sorted(missing)}"


def test_baseline_evaluate_flags_are_present(root_command):
    for flag in BASELINE_EVALUATE_FLAGS:
        assert flag in _opts(_sub(root_command, ["evaluate"])), f"evaluate lost the {flag} flag"


def test_incidents_subcommands_present(root_command):
    registered = _names(_sub(root_command, ["incidents"]))
    assert {"list", "show"} <= registered


def test_monitor_subcommands_present(root_command):
    registered = _names(_sub(root_command, ["monitor"]))
    assert {"start", "status"} <= registered


# ---------------------------------------------------------------------------
# Contract additions
# ---------------------------------------------------------------------------

def test_contract_commands_are_present(root_command):
    """Commands the frozen contract adds on top of the baseline."""
    registered = _names(root_command)
    for command in ("up", "down", "api"):
        assert command in registered, f"the contract requires 'nexus {command}'"


def test_every_read_command_accepts_json_output(root_command):
    """Machine-readable output is part of the contract: the demo script and
    the benchmark harness consume the same interface an operator uses."""
    assert "--json" in _opts(_sub(root_command, ["status"]))
    assert "--json" in _opts(_sub(root_command, ["incidents", "list"]))
    assert "--json" in _opts(_sub(root_command, ["incidents", "show"]))
    assert "--json" in _opts(_sub(root_command, ["evaluate"]))


# ---------------------------------------------------------------------------
# The Node CLI is gone
# ---------------------------------------------------------------------------

def test_node_cli_has_been_removed(repo_root: Path):
    """Phase 1 deleted the Node CLI. Its behaviour is covered by the Typer
    surface assertions above."""
    assert not (repo_root / "cli").exists()
    assert not (repo_root / "cli" / "bin" / "nexus.js").exists()


def test_node_gateway_has_been_removed(repo_root: Path):
    """The Mongo-backed gateway is superseded by nexus.api (ADR 0001, 0010)."""
    assert not (repo_root / "backend" / "gateway").exists()


def test_kafka_javascript_client_has_been_removed(repo_root: Path):
    """ADR 0002: Redpanda and `kafkajs` are gone. The workload fixtures no
    longer declare a Kafka dependency."""
    services_pkg = json.loads(
        (repo_root / "backend" / "services" / "package.json").read_text(encoding="utf-8")
    )
    assert "kafkajs" not in services_pkg.get("dependencies", {})

    for path in (repo_root / "backend" / "services").glob("*.js"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"""(?:from|require\()\s*['"]kafkajs['"]""", text), path.name
        assert "producer.send" not in text, path.name


# ---------------------------------------------------------------------------
# Behaviour
# ---------------------------------------------------------------------------

def test_session_file_location_is_preserved():
    """An operator who used the baseline CLI stays logged in after the port:
    the session file is still `~/.nexus/session.json`."""
    from nexus.cli.client import CONFIG_DIR, SESSION_FILE

    assert CONFIG_DIR.name == ".nexus"
    assert SESSION_FILE.name == "session.json"


def test_api_url_is_configurable_and_not_hardcoded():
    """The CLI must read the API base URL from the environment."""
    import os

    from nexus.cli.client import get_api_url

    previous = os.environ.get("NEXUS_API_URL")
    try:
        os.environ["NEXUS_API_URL"] = "http://example.invalid:9999"
        assert get_api_url() == "http://example.invalid:9999"

        del os.environ["NEXUS_API_URL"]
        os.environ["NEXUS_GATEWAY_URL"] = "http://legacy.invalid:3000"
        assert get_api_url() == "http://legacy.invalid:3000"
    finally:
        os.environ.pop("NEXUS_API_URL", None)
        if previous is not None:
            os.environ["NEXUS_API_URL"] = previous
        else:
            os.environ.pop("NEXUS_GATEWAY_URL", None)


def test_cli_reads_the_gateway_base_url_from_config(repo_root: Path):
    """The baseline requirement: the CLI must not hardcode a base URL."""
    client = (repo_root / "nexus" / "cli" / "client.py").read_text(encoding="utf-8")
    assert "get_api_url" in client
    assert "NEXUS_API_URL" in client
    assert "NEXUS_GATEWAY_URL" in client
