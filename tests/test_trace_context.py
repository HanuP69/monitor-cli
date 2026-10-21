"""W3C trace context.

The format is what makes request attribution possible across services, so
it is tested against the specification rather than against the
implementation's own behaviour.
"""

from __future__ import annotations

import pytest

from nexus.trace import new_span_id, new_trace_id, new_traceparent, parse_traceparent


def test_a_generated_traceparent_has_the_specified_shape():
    """version "-" trace-id "-" parent-id "-" trace-flags"""
    value = new_traceparent()
    parts = value.split("-")

    assert len(parts) == 4
    assert parts[0] == "00"
    assert len(parts[1]) == 32 and int(parts[1], 16) >= 0
    assert len(parts[2]) == 16
    assert parts[3] in {"00", "01"}


def test_generated_ids_are_not_all_zeroes():
    """The specification forbids an all-zero trace id or span id."""
    for _ in range(20):
        assert int(new_trace_id(), 16) != 0
        assert int(new_span_id(), 16) != 0


def test_generated_traceparents_are_unique():
    values = {new_traceparent() for _ in range(200)}
    assert len(values) == 200


def test_the_sampled_flag_is_set_by_default():
    assert new_traceparent().endswith("-01")
    assert new_traceparent(sampled=False).endswith("-00")


def test_an_explicit_trace_id_is_honoured():
    trace_id = "a" * 32
    value = new_traceparent(trace_id=trace_id)
    assert value.split("-")[1] == trace_id


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------

def test_a_well_formed_traceparent_parses():
    parsed = parse_traceparent("00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01")
    assert parsed["version"] == "00"
    assert parsed["trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert parsed["span_id"] == "00f067aa0ba902b7"
    assert parsed["sampled"] is True


def test_an_unsampled_traceparent_parses():
    parsed = parse_traceparent("00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-00")
    assert parsed["sampled"] is False


def test_a_missing_traceparent_is_none():
    assert parse_traceparent(None) is None
    assert parse_traceparent("") is None


@pytest.mark.parametrize(
    "value",
    [
        "not-a-traceparent",
        "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7",       # too few parts
        "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01-99",  # too many
        "00-4bf92f3577b34da6a-00f067aa0ba902b7-01",                    # trace id too short
        "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba90-01",       # span id too short
        "00-zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz-00f067aa0ba902b7-01",    # not hex
        "00-00000000000000000000000000000000-00f067aa0ba902b7-01",    # all-zero trace id
        "00-4bf92f3577b34da6a3ce929d0e0e4736-0000000000000000-01",    # all-zero span id
    ],
)
def test_a_malformed_traceparent_is_none(value):
    """A malformed header is a normal condition, not an error.

    An untraced request must be handled by saying "I cannot establish
    attribution", not by crashing the service that received it.
    """
    assert parse_traceparent(value) is None


def test_uppercase_hex_is_normalised():
    parsed = parse_traceparent("00-4BF92F3577B34DA6A3CE929D0E0E4736-00F067AA0BA902B7-01")
    assert parsed["trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert parsed["span_id"] == "00f067aa0ba902b7"


def test_a_round_trip_preserves_the_trace_id():
    original = new_traceparent()
    parsed = parse_traceparent(original)
    assert parsed["trace_id"] == original.split("-")[1]
    assert parsed["span_id"] == original.split("-")[2]
