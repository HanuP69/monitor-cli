"""JSON serialisation helpers for the API layer.

PostgreSQL's `NUMERIC` arrives from psycopg as a `decimal.Decimal`. FastAPI
and pydantic will happily serialise that as a **string** ("25.4"), which is
wrong for an API: a latency in milliseconds is a number, and a client that
has to parse a string to do arithmetic is a client that will eventually get
it wrong.

Rather than depend on encoder internals — which differ between FastAPI
versions and between pydantic's python and JSON modes — the conversion is
made explicit at the boundary where the rows are read.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any


def num(value: Any) -> float | None:
    """Convert a NUMERIC to a float, preserving None."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def jsonify(value: Any) -> Any:
    """Recursively convert Decimals (and containers holding them) to JSON-safe
    values."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: jsonify(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonify(v) for v in value]
    return value
