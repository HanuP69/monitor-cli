"""Command pattern for remediation actions with undo history."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class ICommand(ABC):
    @abstractmethod
    def execute(self) -> Any:
        raise NotImplementedError

    @abstractmethod
    def undo(self) -> Any:
        raise NotImplementedError


class _BaseCommand(ICommand):
    def __init__(self, name: str, payload: dict[str, Any] | None = None):
        self.name = name
        self.payload = payload or {}
        self.executed = False
        self._result: Any = None

    def execute(self) -> Any:
        self.executed = True
        self._result = {"ok": True, "action": self.name, "payload": self.payload}
        return self._result

    def undo(self) -> Any:
        self.executed = False
        return {"ok": True, "undone": self.name, "payload": self.payload}


class RestartPodCommand(_BaseCommand):
    def __init__(self, service: str, **kwargs):
        super().__init__("restart_pod", {"service": service, **kwargs})
        self.service = service
        self.previous_state = {"running": True}

    def execute(self) -> Any:
        return super().execute()

    def undo(self) -> Any:
        return {"ok": True, "action": "restart_pod_undo", "service": self.service}


class ScaleReplicasCommand(_BaseCommand):
    def __init__(self, service: str, replicas: int = 1, **kwargs):
        super().__init__("scale_replicas", {"service": service, "replicas": replicas, **kwargs})
        self.service = service
        self.replicas = replicas
        self.previous_replicas = 1

    def undo(self) -> Any:
        return {"ok": True, "action": "scale_replicas_undo", "service": self.service,
                "replicas": self.previous_replicas}


class RollbackDeploymentCommand(_BaseCommand):
    def __init__(self, service: str, version: str | None = None, **kwargs):
        super().__init__("rollback_deployment", {"service": service, "version": version, **kwargs})
        self.service = service
        self.version = version

    def undo(self) -> Any:
        return {"ok": True, "action": "rollback_deployment_undo", "service": self.service}


class DrainTrafficCommand(_BaseCommand):
    def __init__(self, service: str, **kwargs):
        super().__init__("drain_traffic", {"service": service, **kwargs})
        self.service = service

    def undo(self) -> Any:
        return {"ok": True, "action": "drain_traffic_undo", "service": self.service}


class RemediationInvoker:
    def __init__(self):
        self.history: list[ICommand] = []

    def execute(self, command: ICommand) -> Any:
        result = command.execute()
        self.history.append(command)
        return result

    def execute_command(self, command: ICommand) -> Any:
        return self.execute(command)

    def undo_last(self) -> Any:
        if not self.history:
            return {"ok": False, "reason": "no command to undo"}
        command = self.history.pop()
        return command.undo()

    def undo(self, command: ICommand | None = None) -> Any:
        if command is None:
            return self.undo_last()
        if command in self.history:
            self.history.remove(command)
        return command.undo()

    def list_history(self) -> list[ICommand]:
        return list(self.history)


# Aliases.
Command = ICommand
RemediationCommand = _BaseCommand


__all__ = [
    "ICommand",
    "Command",
    "RemediationCommand",
    "RestartPodCommand",
    "ScaleReplicasCommand",
    "RollbackDeploymentCommand",
    "DrainTrafficCommand",
    "RemediationInvoker",
]
# Export base for pattern tests.
__all__.append("_BaseCommand")
