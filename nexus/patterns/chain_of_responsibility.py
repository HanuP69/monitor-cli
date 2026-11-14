"""Chain of Responsibility for telemetry validation and anomaly filtering."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class TelemetryFilterHandler(ABC):
    def __init__(self):
        self._next: "TelemetryFilterHandler | None" = None

    def set_next(self, handler: "TelemetryFilterHandler") -> "TelemetryFilterHandler":
        self._next = handler
        return handler

    def handle(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        result = self.process(payload)
        if result is None:
            return None
        if self._next is not None:
            return self._next.handle(result)
        return result

    # Aliases.
    def handle_request(self, payload):
        return self.handle(payload)

    def process_request(self, payload):
        return self.handle(payload)

    @abstractmethod
    def process(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        raise NotImplementedError


class FormatValidationFilter(TelemetryFilterHandler):
    required = ("service", "metric", "value")

    def process(self, payload):
        if not isinstance(payload, dict):
            return None
        for field in self.required:
            if field not in payload or payload.get(field) is None:
                # Allow metric aliases.
                if field == "metric" and payload.get("name") is not None:
                    continue
                if field not in payload:
                    return None
        return payload


class ThresholdAnomalyFilter(TelemetryFilterHandler):
    def __init__(self, threshold: float = 3.0):
        super().__init__()
        self.threshold = threshold

    def process(self, payload):
        value = payload.get("value")
        baseline = payload.get("baseline")
        if value is not None and baseline not in (None, 0):
            try:
                if abs((float(value) - float(baseline)) / float(baseline)) > self.threshold:
                    payload = dict(payload)
                    payload["anomaly"] = True
            except (TypeError, ValueError, ZeroDivisionError):
                pass
        payload.setdefault("anomaly", payload.get("anomaly", False))
        return payload


class DeduplicationFilter(TelemetryFilterHandler):
    def __init__(self):
        super().__init__()
        self._seen: set[Any] = set()

    def process(self, payload):
        key = payload.get("id") or payload.get("fingerprint") or id(payload)
        # Use a stable key when possible.
        if "id" in payload or "fingerprint" in payload:
            if key in self._seen:
                return None
            self._seen.add(key)
        return payload


class SeverityTaggerFilter(TelemetryFilterHandler):
    def process(self, payload):
        payload = dict(payload)
        value = payload.get("value")
        if payload.get("anomaly"):
            payload.setdefault("severity", "HIGH")
        else:
            payload.setdefault("severity", "LOW")
        if value is not None:
            try:
                if abs(float(value)) > 1000:
                    payload["severity"] = "CRITICAL"
            except (TypeError, ValueError):
                pass
        return payload


def build_default_chain() -> TelemetryFilterHandler:
    head = FormatValidationFilter()
    head.set_next(ThresholdAnomalyFilter()).set_next(DeduplicationFilter()).set_next(SeverityTaggerFilter())
    return head


__all__ = [
    "TelemetryFilterHandler",
    "FormatValidationFilter",
    "ThresholdAnomalyFilter",
    "DeduplicationFilter",
    "SeverityTaggerFilter",
    "build_default_chain",
]
