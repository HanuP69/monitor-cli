"""W3C trace context helpers.

The format is specified in the W3C Trace Context recommendation:

    traceparent = version "-" trace-id "-" parent-id "-" trace-flags
    version     = 2 hex digits, currently "00"
    trace-id    = 32 hex digits, not all zero
    parent-id   = 16 hex digits, not all zero
    trace-flags = 2 hex digits; "01" means sampled

The *services* use the OpenTelemetry SDK's own propagator — this module is
only for the operators of the system: the workload generator that starts a
trace, and anything else that needs to join an existing one.

Generating ids here rather than in the SDK is deliberate for one reason:
the workload generator is not a service. It has no span of its own to
inject from, it needs to *create* a trace that the whole chain joins, and
the SDK has no API for "act as the remote peer".
"""

from __future__ import annotations

import secrets

__all__ = [
    "new_trace_id",
    "new_span_id",
    "new_traceparent",
    "parse_traceparent",
    "TRACEPARENT_VERSION",
]

TRACEPARENT_VERSION = "00"


def new_trace_id() -> str:
    """A 32-hex-digit trace id. Must not be all zeroes."""
    return secrets.token_hex(16)


def new_span_id() -> str:
    """A 16-hex-digit span id. Must not be all zeroes."""
    return secrets.token_hex(8)


def new_traceparent(trace_id: str | None = None, span_id: str | None = None,
                    sampled: bool = True) -> str:
    """Build a `traceparent` header value."""
    trace_id = trace_id or new_trace_id()
    span_id = span_id or new_span_id()
    flags = "01" if sampled else "00"
    return f"{TRACEPARENT_VERSION}-{trace_id}-{span_id}-{flags}"


def parse_traceparent(value: str | None) -> dict | None:
    """Parse a `traceparent` header.

    Returns None for a missing or malformed value rather than raising: an
    untraced request is a normal condition, and the system must say "I
    cannot establish attribution" rather than fail.
    """
    if not value:
        return None

    parts = value.strip().split("-")
    if len(parts) != 4:
        return None

    version, trace_id, span_id, flags = parts
    if len(trace_id) != 32 or len(span_id) != 16:
        return None
    if not all(c in "0123456789abcdefABCDEF" for c in trace_id + span_id):
        return None
    if int(trace_id, 16) == 0 or int(span_id, 16) == 0:
        return None

    return {
        "version": version,
        "trace_id": trace_id.lower(),
        "span_id": span_id.lower(),
        "sampled": flags.lower().endswith("1"),
        "flags": flags.lower(),
    }
