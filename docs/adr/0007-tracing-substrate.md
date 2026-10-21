# ADR 0007 — W3C traceparent propagation with a Postgres spans table

**Status:** Accepted · 2026-10-22
**Milestone:** Phase 2 — Telemetry spine

## Context

The differentiator requested for this project is **request-level attribution**:
given an incident, identify which request caused it, what happened to it
across services, and how the failure propagated. Example target:

```
POST /orders  (trace tr-91af)
  order-service    ok
    mongodb query  SLOW (3120 ms)
    connection pool SATURATED (wait 3000 ms)
  order-service    504
nginx              504
```

Today there is no substrate for this at all:

- `backend/services/order.js:49` calls inventory with `fetch(...)` and **no
  trace headers**. Same at `:60` for payment.
- `backend/services/payment.js:64` calls `redis.set(...)` with **no
  correlation id** — so the database hop is invisible.
- No service emits a structured log line. There is no `trace_id`,
  `request_id`, severity or event code anywhere.
- No NGINX exists in the compose file at all.

Without propagation, attribution is impossible. The user has stated the
constraint precisely: *"NGINX access logs alone cannot establish the full
request path."*

The realistic options are (a) full OpenTelemetry with a collector and a
trace backend, or (b) OpenTelemetry SDKs with a custom exporter that writes
into our own store.

## Decision

**Use the OpenTelemetry JS SDK for context propagation and span creation,
with a custom `SpanExporter` that POSTs spans to NEXUS's own FastAPI ingest
endpoint. Spans land in a PostgreSQL `spans` table.**

- Span format is OpenTelemetry-compatible (`trace_id`, `span_id`,
  `parent_span_id`, `service.name`, `span.name`, `duration_ms`, `status`).
- W3C `traceparent` headers are propagated across HTTP and recorded for the
  Redis hop.
- The `spans` table is indexed on `(trace_id, start_time)` and
  `(service, start_time)`.
- Structured log lines are emitted as OTel log records carrying the same
  `trace_id`/`span_id`, stored in `log_events`.
- **No collector, no Jaeger, no Tempo.** The ingest endpoint is ours, so
  span loss is visible in our own metrics rather than hidden in someone
  else's pipeline.

Decision was taken jointly with the "keep the Node microservices" decision:
using the real OTel JS SDK (rather than hand-rolling header propagation)
removes the main risk of the hand-rolled approach — a missing hop silently
breaking attribution.

## Consequences

**Positive**
- Request attribution becomes buildable, and the evidence for a diagnosis is
  a queryable span tree rather than a narrative.
- `nexus diagnosis explain INC-1042` can print the actual request path.
- One fewer service to run, and one fewer failure mode to explain.
- Because the SDK is real OTel, moving to a collector later is a
  configuration change, not a rewrite.

**Negative**
- A custom exporter is code we own and must keep working. If the ingest
  endpoint is down, spans are buffered in-process and dropped on overflow —
  **span loss must be counted and reported**, not swallowed.
- Postgres is not a trace store. At high volume the `spans` table becomes
  write-heavy. Mitigation: time-windowed retention (default 7 days), batched
  inserts, and a `span_ingest_dropped_total` counter.

**Rejected alternatives**
- *Full OTel + Jaeger/Tempo.* Two more services, a collector failure mode,
  and an extra failure mode in the demo — for a capability we get from
  Postgres anyway. Revisit if NEXUS leaves single-host deployment.
- *Hand-rolled `traceparent` propagation.* Avoids the dependency but the
  failure mode is silent: forget one hop and attribution quietly produces a
  wrong answer instead of an error.
- *NGINX access logs as the attribution source.* Cannot see past the proxy.
  Explicitly rejected by the user.

**Guardrail:** metric labels must never contain `trace_id` or `request_id`.
Request-level detail lives in `spans` and `log_events`; metrics carry only
bounded labels (`service`, `route`, `status_class`). Cardinality explosion
is a real production failure mode and is called out here so it is not
introduced later.
