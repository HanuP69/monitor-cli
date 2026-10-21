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

---

## What was built (Phase 2)

| Piece | Choice |
| --- | --- |
| SDK | `@opentelemetry/api` 1.9.x + `sdk-trace-node` 1.30.x, pinned |
| Propagator | The SDK's own `W3CTraceContextPropagator` |
| Exporter | Ours. A `SpanExporter` that POSTs to `POST /api/ingest/spans` |
| Collector | **None** |
| Edge | NGINX with JSON access logs, forwarding the `traceparent` |
| Store | `spans` in PostgreSQL, keyed by `(trace_id, span_id)` |

### Version pinning

The packages are pinned to the 1.x line, and `@opentelemetry/api` is pinned
to `^1.9.0` rather than `^1.10.0`, because `@opentelemetry/core@1.30.1`
declares a peer dependency of `>=1.0.0 <1.10.0`. The 2.x line renames
`Resource` to `resourceFromAttributes` and moves the semantic conventions,
so mixing versions would break at import time.

### Why NGINX does not create spans

The official NGINX image has no OpenTracing module, so NGINX cannot
originate a span. It forwards the client's `traceparent` to the upstream
and records it in its access log, which is enough for the edge to *join* a
trace without contributing a hop.

This is a deliberate trade and it is stated rather than hidden: **NGINX
access logs alone cannot establish a request path.** The application hops
carry the spans; NGINX carries the evidence that it was there. The access
log records the upstream address and the upstream status separately, so a
502 *at* the edge can be told apart from a 502 *because of* the edge.

### One more thing NGINX taught us

NGINX resolves the hostnames in an `upstream` block **once, at startup**.
A recreated service container gets a new IP, and NGINX keeps sending
traffic to the old one — producing a 502 at the edge while the application
is perfectly healthy. That is the symptom-versus-cause distinction this
project is built on, reproduced by the edge itself. The fix is to resolve
at request time:

```nginx
resolver 127.0.0.11 valid=10s ipv6=off;
set $upstream http://order-service:3001;
proxy_pass $upstream$request_uri;
```

The cost is upstream keepalive, which is a fair trade for not caching an
address that can go stale.

### The silent exporter

The first exporter produced **zero spans** while everything looked healthy.
The cause was a single line that called `.toFixed()` on `span.duration`,
which is an `HrTime` tuple in OpenTelemetry JS 1.30, not a number. The
exception was thrown inside the exporter on every span, and the SDK routed
it to its diagnostic logger — **which discards everything by default**.

The SDK's silence is the point worth remembering: *an absence of telemetry
is indistinguishable from an absence of events.* The fixtures now install a
real diagnostic logger, the exporter reports conversion failures loudly, and
it keeps `dropped` / `failed` counters. See `docs/claims-audit.md` §5.1.
