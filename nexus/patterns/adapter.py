"""Adapter pattern for telemetry format harmonisation."""

from __future__ import annotations

from typing import Any

from .factory import (
    ITelemetryAdapter,
    OpenTelemetryAdapter,
    JaegerTraceAdapter,
    PrometheusAdapter,
)


class TelemetryAdapter(ITelemetryAdapter):
    """Generic adapter base."""

    source = "generic"

    def adapt(self, payload):
        return dict(payload)


class Adapter(TelemetryAdapter):
    pass


# Ensure commonly expected names exist.
__all__ = [
    "TelemetryAdapter",
    "Adapter",
    "OpenTelemetryAdapter",
    "JaegerTraceAdapter",
    "PrometheusAdapter",
]
