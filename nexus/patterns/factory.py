"""Factory and Abstract Factory for telemetry adapters and notifiers."""

from __future__ import annotations

from typing import Any


class TelemetryAdapter(ABC := object):
    source: str = "base"

    def adapt(self, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(payload)


# Avoid ABC import issue by using object base above; redefine cleanly below.
from abc import ABC, abstractmethod


class ITelemetryAdapter(ABC):
    source: str = "base"

    @abstractmethod
    def adapt(self, payload: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError


class PrometheusAdapter(ITelemetryAdapter):
    source = "prometheus"

    def adapt(self, payload):
        return {
            "source": self.source,
            "metric": payload.get("metric") or payload.get("__name__"),
            "value": payload.get("value"),
            "timestamp": payload.get("timestamp") or payload.get("time"),
            "labels": payload.get("labels", {}),
            "raw": payload,
        }


class DatadogAdapter(ITelemetryAdapter):
    source = "datadog"

    def adapt(self, payload):
        return {
            "source": self.source,
            "metric": payload.get("metric") or payload.get("name"),
            "value": payload.get("value") or payload.get("points", [None])[-1] if payload.get("points") else payload.get("value"),
            "timestamp": payload.get("timestamp") or payload.get("ts"),
            "tags": payload.get("tags", []),
            "raw": payload,
        }


class SyntheticAdapter(ITelemetryAdapter):
    source = "synthetic"

    def adapt(self, payload):
        out = dict(payload)
        out.setdefault("source", self.source)
        return out


class OpenTelemetryAdapter(ITelemetryAdapter):
    source = "opentelemetry"

    def adapt(self, payload):
        return {
            "source": self.source,
            "metric": payload.get("name") or payload.get("metric"),
            "value": payload.get("value"),
            "timestamp": payload.get("timeUnixNano") or payload.get("timestamp"),
            "attributes": payload.get("attributes", {}),
            "raw": payload,
        }


class JaegerTraceAdapter(ITelemetryAdapter):
    source = "jaeger"

    def adapt(self, payload):
        return {
            "source": self.source,
            "trace_id": payload.get("traceID") or payload.get("trace_id"),
            "span_id": payload.get("spanID") or payload.get("span_id"),
            "operation": payload.get("operationName") or payload.get("operation"),
            "duration": payload.get("duration"),
            "raw": payload,
        }


class TelemetryAdapterFactory:
    _registry = {
        "prometheus": PrometheusAdapter,
        "datadog": DatadogAdapter,
        "synthetic": SyntheticAdapter,
        "opentelemetry": OpenTelemetryAdapter,
        "jaeger": JaegerTraceAdapter,
    }

    @classmethod
    def create(cls, source: str) -> ITelemetryAdapter:
        source = (source or "").lower()
        if source not in cls._registry:
            raise ValueError(f"unknown telemetry source: {source}")
        return cls._registry[source]()

    @classmethod
    def register(cls, source: str, adapter_cls) -> None:
        cls._registry[source.lower()] = adapter_cls


class NotificationFactory:
    _channels = {}

    @classmethod
    def create(cls, channel: str, **kwargs):
        channel = (channel or "").lower()
        # Lazy import to avoid circular imports.
        from .observer import (
            SlackNotificationObserver,
            PagerDutyObserver,
            EmailNotificationObserver,
            AuditLogObserver,
        )
        mapping = {
            "slack": lambda: SlackNotificationObserver(**kwargs),
            "pagerduty": lambda: PagerDutyObserver(**kwargs),
            "email": lambda: EmailNotificationObserver(**kwargs),
            "audit": lambda: AuditLogObserver(),
        }
        if channel not in mapping:
            raise ValueError(f"unknown notification channel: {channel}")
        return mapping[channel]()

    @classmethod
    def register(cls, channel: str, factory) -> None:
        cls._channels[channel.lower()] = factory


# Remove accidental first class definition confusion by deleting module-level TelemetryAdapter alias above.
try:
    del TelemetryAdapter
except NameError:
    pass


__all__ = [
    "ITelemetryAdapter",
    "PrometheusAdapter",
    "DatadogAdapter",
    "SyntheticAdapter",
    "OpenTelemetryAdapter",
    "JaegerTraceAdapter",
    "TelemetryAdapterFactory",
    "NotificationFactory",
]
