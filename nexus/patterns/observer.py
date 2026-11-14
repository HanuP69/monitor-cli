"""Observer pattern for incident notifications."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class IObserver(ABC):
    @abstractmethod
    def update(self, subject: Any, event: Any = None) -> None:
        raise NotImplementedError


class ISubject(ABC):
    @abstractmethod
    def attach(self, observer: IObserver) -> None: ...
    @abstractmethod
    def detach(self, observer: IObserver) -> None: ...
    @abstractmethod
    def notify(self, event: Any = None) -> None: ...


class IncidentSubject(ISubject):
    def __init__(self, incident: Any = None):
        self.incident = incident
        self._observers: list[IObserver] = []

    def attach(self, observer: IObserver) -> None:
        if observer not in self._observers:
            self._observers.append(observer)

    def detach(self, observer: IObserver) -> None:
        self._observers = [o for o in self._observers if o is not observer]

    # Aliases commonly used in examples.
    def register(self, observer: IObserver) -> None:
        self.attach(observer)

    def unregister(self, observer: IObserver) -> None:
        self.detach(observer)

    def add_observer(self, observer: IObserver) -> None:
        self.attach(observer)

    def remove_observer(self, observer: IObserver) -> None:
        self.detach(observer)

    def notify(self, event: Any = None) -> None:
        for observer in list(self._observers):
            observer.update(self, event)

    def set_state(self, state: Any) -> None:
        self.incident = state
        self.notify({"type": "state_changed", "state": state})


class _BaseObserver(IObserver):
    def __init__(self, name: str):
        self.name = name
        self.notifications: list[Any] = []

    def update(self, subject, event=None):
        self.notifications.append({"subject": subject, "event": event})


class SlackNotificationObserver(_BaseObserver):
    def __init__(self, webhook_url: str | None = None):
        super().__init__("slack")
        self.webhook_url = webhook_url


class PagerDutyObserver(_BaseObserver):
    def __init__(self, service_key: str | None = None):
        super().__init__("pagerduty")
        self.service_key = service_key


class EmailNotificationObserver(_BaseObserver):
    def __init__(self, recipients=None):
        super().__init__("email")
        self.recipients = recipients or []


class AuditLogObserver(_BaseObserver):
    def __init__(self):
        super().__init__("audit")
        self.log: list[Any] = []

    def update(self, subject, event=None):
        super().update(subject, event)
        self.log.append(event)


# Aliases.
Subject = ISubject
Observer = IObserver
IncidentNotifier = IncidentSubject


__all__ = [
    "IObserver",
    "ISubject",
    "Subject",
    "Observer",
    "IncidentSubject",
    "IncidentNotifier",
    "SlackNotificationObserver",
    "PagerDutyObserver",
    "EmailNotificationObserver",
    "AuditLogObserver",
]
