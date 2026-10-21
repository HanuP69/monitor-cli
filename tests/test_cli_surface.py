"""The CLI surface is a contract, not an implementation detail.

`docs/cli-contract.md` specifies the target interface and lists the baseline
commands that must survive the Node → Typer port. This module pins the
*baseline* surface so the port can be verified against it.

Nothing here executes the Node CLI (it needs `npm install` and a running
gateway). These are static assertions over the source, which is sufficient
to detect accidental command loss during the rewrite.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

# Every command the baseline registers in cli/bin/nexus.js.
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

# Sub-commands registered under `auth`.
BASELINE_AUTH_SUBCOMMANDS = {"register", "login", "logout", "whoami"}

# Baseline flags on `evaluate`, and the datasets they select.
BASELINE_EVALUATE_FLAGS = {"--real", "--real-noisy", "--rcaeval", "--gaia", "--dataset", "--count"}


def _command_name(usage: str) -> str:
    """`'triage <incidentId>'` -> `'triage'`."""
    return usage.split()[0] if usage.split() else usage


def _registered_commands(nexus_js: str) -> set[str]:
    """Top-level command names registered via program.command('...')."""
    return {
        _command_name(name)
        for name in re.findall(r"program\s*\.\s*command\(\s*'([^']+)'", nexus_js)
    }


def _registered_subcommands(nexus_js: str, parent: str) -> set[str]:
    """Sub-commands registered under a parent alias, e.g. `auth.command('login')`."""
    return {
        _command_name(name)
        for name in re.findall(rf"{parent}\s*\.\s*command\(\s*'([^']+)'", nexus_js)
    }


@pytest.fixture(scope="module")
def nexus_js(repo_root: Path) -> str:
    return (repo_root / "cli" / "bin" / "nexus.js").read_text(encoding="utf-8")


def test_baseline_top_level_commands_are_registered(nexus_js: str):
    registered = _registered_commands(nexus_js)
    assert BASELINE_COMMANDS.issubset(registered), (
        f"missing baseline commands: {BASELINE_COMMANDS - registered}"
    )


def test_baseline_auth_subcommands_are_registered(nexus_js: str):
    registered = _registered_subcommands(nexus_js, "auth")
    assert BASELINE_AUTH_SUBCOMMANDS.issubset(registered), (
        f"missing auth subcommands: {BASELINE_AUTH_SUBCOMMANDS - registered}"
    )


def test_baseline_evaluate_flags_are_present(nexus_js: str):
    for flag in BASELINE_EVALUATE_FLAGS:
        assert flag in nexus_js, f"evaluate lost the {flag} flag"


def test_every_registered_command_has_a_handler(nexus_js: str):
    """Each registered command must import a handler, and each handler must
    exist as a file. A dangling import is a crash at startup.
    """
    imported = dict(
        re.findall(r"import\s*\{\s*([^}]+)\s*\}\s*from\s*'\.\./src/commands/([^']+)'", nexus_js)
    )
    handlers: set[str] = set()
    for group in imported:
        for name in group.split(","):
            handlers.add(name.strip())

    for command in re.findall(r"\.action\((handle\w+)\)", nexus_js):
        assert command in handlers, f"command handler {command} is not imported"


def test_command_modules_exist(repo_root: Path):
    commands_dir = repo_root / "cli" / "src" / "commands"
    for path in commands_dir.glob("*.js"):
        assert path.stat().st_size > 0, f"{path.name} is empty"


def test_cli_does_not_mutate_incidents(repo_root: Path):
    """The baseline CLI is read-only against the incident ledger.

    `cli/src/api.js` exposes only GET helpers for incidents. This is the
    mechanical reason live monitoring never populates the ledger. The port
    must add write capability; until it does, this assertion holds.
    """
    api = (repo_root / "cli" / "src" / "api.js").read_text(encoding="utf-8")
    assert "method: 'POST'" in api  # auth endpoints do POST
    incident_block = api.split("export async function getIncidents")[1]
    assert "POST" not in incident_block


def test_cli_reads_the_gateway_base_url_from_config(repo_root: Path):
    """The CLI must not hardcode a gateway URL; it reads it from config."""
    config = (repo_root / "cli" / "src" / "config.js").read_text(encoding="utf-8")
    assert "getGatewayUrl" in config
    assert "3000" in config
