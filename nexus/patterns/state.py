"""State pattern for the incident lifecycle."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class IIncidentState(ABC):
    name: str = "base"

    @abstractmethod
    def handle(self, machine: "IncidentStateMachine", event: str, **kwargs) -> None:
        raise NotImplementedError

    def on_enter(self, machine: "IncidentStateMachine") -> None:
        pass

    def can_transition_to(self, next_state: "IIncidentState") -> bool:
        return True


class TriggeredState(IIncidentState):
    name = "TRIGGERED"

    def handle(self, machine, event, **kwargs):
        if event in {"investigate", "start_investigation"}:
            machine.transition_to(InvestigatingState())
        elif event in {"require_action", "action_required"}:
            machine.transition_to(ActionRequiredState())
        elif event in {"resolve"}:
            machine.transition_to(ResolvedState())

    def can_transition_to(self, next_state):
        return isinstance(next_state, (InvestigatingState, ActionRequiredState, ResolvedState))


class InvestigatingState(IIncidentState):
    name = "INVESTIGATING"

    def handle(self, machine, event, **kwargs):
        if event in {"action_required", "require_action"}:
            machine.transition_to(ActionRequiredState())
        elif event in {"resolve", "diagnosed"}:
            machine.transition_to(ResolvedState())
        elif event in {"reopen", "triggered"}:
            machine.transition_to(TriggeredState())

    def can_transition_to(self, next_state):
        return isinstance(next_state, (ActionRequiredState, ResolvedState, TriggeredState))


class ActionRequiredState(IIncidentState):
    name = "ACTION_REQUIRED"

    def handle(self, machine, event, **kwargs):
        if event in {"resolve", "resolved"}:
            machine.transition_to(ResolvedState())
        elif event in {"investigate"}:
            machine.transition_to(InvestigatingState())

    def can_transition_to(self, next_state):
        return isinstance(next_state, (ResolvedState, InvestigatingState))


class ResolvedState(IIncidentState):
    name = "RESOLVED"

    def handle(self, machine, event, **kwargs):
        if event in {"reopen", "triggered"}:
            machine.transition_to(TriggeredState())

    def can_transition_to(self, next_state):
        return isinstance(next_state, TriggeredState)


class IncidentStateMachine:
    def __init__(self, initial: IIncidentState | None = None):
        self.current_state: IIncidentState = initial or TriggeredState()
        self.history: list[str] = [self.current_state.name]
        self.current_state.on_enter(self)

    _STATE_MAP = {
        "triggered": TriggeredState,
        "investigating": InvestigatingState,
        "action_required": ActionRequiredState,
        "actionrequired": ActionRequiredState,
        "resolved": ResolvedState,
    }

    def transition_to(self, state) -> bool:
        if isinstance(state, str):
            cls = self._STATE_MAP.get(state.lower().replace(" ", "_"))
            if cls is None:
                return False
            state = cls()
        if not self.current_state.can_transition_to(state):
            return False
        self.current_state = state
        self.history.append(state.name)
        state.on_enter(self)
        return True

    def set_state(self, state):
        return self.transition_to(state)

    def handle(self, event: str, **kwargs) -> None:
        self.current_state.handle(self, event, **kwargs)

    @property
    def state(self) -> str:
        return self.current_state.name

    def is_resolved(self) -> bool:
        return isinstance(self.current_state, ResolvedState)


# Aliases.
IncidentState = IIncidentState
StateMachine = IncidentStateMachine


__all__ = [
    "IIncidentState",
    "IncidentState",
    "TriggeredState",
    "InvestigatingState",
    "ActionRequiredState",
    "ResolvedState",
    "IncidentStateMachine",
    "StateMachine",
]
