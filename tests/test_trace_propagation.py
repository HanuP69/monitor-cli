"""End-to-end trace propagation.

This is the test that proves the differentiator: a request that enters
through the edge proxy leaves a **connected** trace across every service
it touched, with the right parent-child relationships.

It requires the full stack (NGINX, the three services and the API), so it
skips itself, loudly, when the stack is not running.

What it asserts, in order of importance:

1. The trace context survives the edge. The root server span's parent must
   be the span id the *client* put in the `traceparent` header.
2. Every hop is present. A missing hop would silently break attribution,
   which is why this is a test and not a manual inspection.
3. The parent-child relationships are correct, so the trace can be read as
   a tree rather than a flat list.
"""

from __future__ import annotations

import time
import uuid

import pytest


def _stack_available() -> tuple[bool, str]:
    try:
        import httpx

        for url in ("http://127.0.0.1:8000/api/health", "http://127.0.0.1:8080/health"):
            response = httpx.get(url, timeout=5)
            if response.status_code != 200:
                return False, f"{url} returned {response.status_code}"
        return True, ""
    except Exception as exc:
        return False, f"the stack is not reachable ({exc}) — run 'nexus up'"


AVAILABLE, REASON = _stack_available()

pytestmark = pytest.mark.skipif(
    not AVAILABLE,
    reason=REASON + " (the trace test needs NGINX and the three services)",
)

EDGE_URL = "http://127.0.0.1:8080"
API_URL = "http://127.0.0.1:8000"


@pytest.fixture(scope="module")
def traced_request():
    """Send one request through the edge with a fresh trace, and return the
    trace id, the client span id and the resulting spans."""
    import httpx

    from nexus.trace import new_traceparent

    traceparent = new_traceparent()
    version, trace_id, span_id, flags = traceparent.split("-")

    response = httpx.post(
        f"{EDGE_URL}/orders",
        json={"amount": 120, "items": ["sku_a"]},
        headers={"traceparent": traceparent, "Content-Type": "application/json"},
        timeout=30,
    )
    assert response.status_code == 201, response.text

    # The exporters flush on a short interval.
    deadline = time.time() + 20
    spans = []
    while time.time() < deadline:
        trace = httpx.get(f"{API_URL}/api/ingest/traces/{trace_id}", timeout=15).json()
        spans = trace.get("spans", [])
        if len(spans) >= 6:
            break
        time.sleep(0.5)

    return {
        "trace_id": trace_id,
        "client_span_id": span_id,
        "spans": spans,
    }


def test_the_request_succeeded_through_the_edge(traced_request):
    assert traced_request["spans"], "the request produced no spans at all"


def test_the_trace_context_survived_the_edge_proxy(traced_request):
    """The root server span's parent must be the client's span id.

    This is the assertion that proves NGINX forwarded the `traceparent`
    rather than starting a fresh trace. If NGINX dropped the header, the
    root span would have no parent — and every downstream hop would still
    be internally consistent, which is exactly why this needs to be
    asserted rather than eyeballed.
    """
    spans = traced_request["spans"]
    root = next(
        (s for s in spans
         if s["name"] == "POST /orders" and s["service"] == "order-service"),
        None,
    )
    assert root is not None, "the order-service server span is missing"
    assert root["parent_span_id"] == traced_request["client_span_id"], (
        "the trace context did not survive the edge proxy: the root span's "
        f"parent is {root['parent_span_id']}, expected {traced_request['client_span_id']}"
    )


def test_every_hop_in_the_chain_is_present(traced_request):
    """A missing hop would silently break attribution."""
    names = {(s["service"], s["name"]) for s in traced_request["spans"]}

    expected = {
        ("order-service", "POST /orders"),      # the edge -> order hop
        ("order-service", "POST /inventory"),   # order -> inventory
        ("inventory-service", "POST /inventory"),
        ("order-service", "POST /payments"),    # order -> payment
        ("payment-service", "POST /payments"),
        ("payment-service", "SET payment_idempotency"),  # payment -> redis
    }
    missing = expected - names
    assert not missing, f"the trace is missing hops: {sorted(missing)}"


def test_the_spans_form_a_tree(traced_request):
    """Each span's parent must be present in the trace, or be the caller.

    The root span's parent is the span id the *client* put in the
    `traceparent` header. That span lives outside the system — it is the
    caller's — so it is legitimately absent from the trace. Everything
    else must be a span we recorded.
    """
    spans = traced_request["spans"]
    by_id = {s["span_id"]: s for s in spans}
    external = traced_request["client_span_id"]

    for span in spans:
        parent = span["parent_span_id"]
        if parent is None or parent == external:
            continue
        assert parent in by_id, (
            f"span {span['name']} has a parent that is not in the trace: {parent}"
        )


def test_exactly_one_span_has_the_caller_as_its_parent(traced_request):
    """The trace has a single root: the request that entered the system."""
    spans = traced_request["spans"]
    external = traced_request["client_span_id"]
    roots = [s for s in spans if s["parent_span_id"] == external]
    assert len(roots) == 1, f"expected one root span, found {len(roots)}"
    assert roots[0]["name"] == "POST /orders"


def test_the_redis_hop_is_a_child_of_the_payment_span(traced_request):
    """The database operation is inside the request that caused it."""
    spans = traced_request["spans"]
    by_id = {s["span_id"]: s for s in spans}

    redis_span = next(
        (s for s in spans if s["name"] == "SET payment_idempotency"), None
    )
    assert redis_span is not None

    payment_span = by_id.get(redis_span["parent_span_id"])
    assert payment_span is not None
    assert payment_span["name"] == "POST /payments"
    assert payment_span["service"] == "payment-service"


def test_the_spans_carry_durations(traced_request):
    """A span with no duration cannot support a latency diagnosis."""
    for span in traced_request["spans"]:
        assert span["duration_ms"] is not None, f"{span['name']} has no duration"
        assert isinstance(span["duration_ms"], float)
        assert span["duration_ms"] >= 0


def test_the_spans_are_ordered_by_start_time(traced_request):
    """The trace has to read as a timeline, not a bag of events."""
    spans = traced_request["spans"]
    starts = [s["start_time"] for s in spans]
    assert starts == sorted(starts), "the spans are not in start-time order"


def test_the_root_span_starts_before_its_children(traced_request):
    """Microsecond precision matters here.

    A server span and the client span it starts are often less than a
    millisecond apart. Truncating timestamps to milliseconds made the
    child sort before its parent.
    """
    spans = traced_request["spans"]
    by_id = {s["span_id"]: s for s in spans}

    root = next(s for s in spans if s["name"] == "POST /orders")
    client_span = next(
        s for s in spans
        if s["service"] == "order-service" and s["name"] == "POST /payments"
    )
    assert root["start_time"] <= client_span["start_time"]


def test_the_health_checks_are_not_traced(traced_request):
    """Container health checks are not business requests.

    They run every few seconds and would bury the traces that matter.
    """
    for span in traced_request["spans"]:
        assert "health" not in span["name"]
        assert "metrics" not in span["name"]


def test_a_request_without_a_traceparent_is_still_served(api=None):
    """An untraced request is a normal condition.

    The service must serve it and start its own trace, rather than
    crashing. NEXUS then reports that attribution could not be established
    from the caller's side — which is honest, and different from failing.
    """
    import httpx

    response = httpx.post(
        f"{EDGE_URL}/orders",
        json={"amount": 10, "items": ["sku_b"]},
        headers={"Content-Type": "application/json"},
        timeout=30,
    )
    assert response.status_code == 201, response.text


def test_a_malformed_traceparent_does_not_break_the_request():
    """A broken header must not take the service down."""
    import httpx

    response = httpx.post(
        f"{EDGE_URL}/orders",
        json={"amount": 10, "items": ["sku_b"]},
        headers={"traceparent": "garbage", "Content-Type": "application/json"},
        timeout=30,
    )
    assert response.status_code == 201, response.text
