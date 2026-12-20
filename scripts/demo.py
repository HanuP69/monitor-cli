"""Interactive demo for a disposable local Compose stack."""

import sys
from getpass import getpass

from nexus import chaos
from nexus.cli.app import app
from nexus.cli.client import NexusClient, NexusError
from nexus.cli.ops import _render_chaos_report


def cli(*args: str) -> None:
    print("\n$ nexus", *args, file=sys.stderr, flush=True)
    app(args=list(args), standalone_mode=False)


def main() -> None:
    cli("up")
    with NexusClient() as client:
        try:
            client.whoami()
        except NexusError:
            email = input("Local operator email (existing or new): ").strip()
            password = getpass("Password: ")
            if input("Create a new operator? [y/N] ").lower() == "y":
                cli_args = ["register", email, password, "Demo Operator"]
            else:
                cli_args = ["login", email, password]
            app(args=["auth", *cli_args], standalone_mode=False)

        cli("stress", "--requests", "200", "--concurrency", "8")
        cli("chaos", "list")
        input("Press Enter to stop the local worker and simulate a crash after reading a job. ")
        report = chaos.run("worker-crash-after-read")
        _render_chaos_report(report)
        if not report["passed"]:
            raise SystemExit(1)

        incident_id = report["incident_id"]
        cli("incidents", "show", incident_id)
        cli("knowledge", "search", "redis connection pool", "--top-k", "3")
        for action in client.incident(incident_id)["data"]["actions"]:
            action_id = action["action_id"]
            cli("actions", "show", action_id)
            reason = input("Reason to approve and execute this sandbox action (Enter to skip): ").strip()
            if reason:
                cli("actions", "approve", action_id, "--reason", reason)
                cli("actions", "execute", action_id)
                cli("actions", "verify", action_id)
                cli("incidents", "verify", incident_id)

    cli("evaluate", "--dataset", "synthetic", "--count", "600", "--seed", "11")


if __name__ == "__main__":
    try:
        main()
    except NexusError as exc:
        raise SystemExit(str(exc)) from exc
