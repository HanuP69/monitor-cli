/**
 * OpenTelemetry bootstrap for the NEXUS workload fixtures.
 *
 * ADR 0007: use the real OpenTelemetry SDK for context propagation and span
 * creation, with a **custom exporter** that writes into NEXUS's own ingest
 * endpoint. There is no collector, no Jaeger and no Tempo — the spans land in
 * a PostgreSQL table that `nexus` can query directly.
 *
 * Why the real SDK rather than hand-rolled header propagation: the failure
 * mode of hand-rolling is silent. Forget one hop and attribution quietly
 * produces a *wrong* answer instead of an error. The SDK's W3C propagator
 * is the reference implementation of the `traceparent` format, and using it
 * means the format is right by construction.
 *
 * The services are *fixtures*, not product code. Their job is to produce a
 * realistic, traceable failure environment.
 */

import { context, diag, DiagLogLevel, propagation, trace, SpanKind, SpanStatusCode } from '@opentelemetry/api';
import { W3CTraceContextPropagator } from '@opentelemetry/core';
import { Resource } from '@opentelemetry/resources';
import { SemanticResourceAttributes } from '@opentelemetry/semantic-conventions';
import { NodeTracerProvider, SimpleSpanProcessor } from '@opentelemetry/sdk-trace-node';

// The OpenTelemetry SDK's default diagnostic logger discards everything.
// That is how an exporter that throws on every span can sit there
// exporting nothing while the service looks perfectly healthy — which is
// precisely the failure mode this project exists to detect, so it is not
// acceptable here. The SDK's internal errors go to stderr, loudly.
diag.setLogger(
  {
    error: (...args) => console.error('[otel:error]', ...args),
    warn: (...args) => console.warn('[otel:warn]', ...args),
    info: () => {},
    debug: () => {},
  },
  DiagLogLevel.WARN,
);

const SERVICE_NAME = process.env.SERVICE_NAME || 'unknown-service';
const INGRESS_URL = process.env.NEXUS_INGEST_URL || 'http://localhost:8000';
const FLUSH_INTERVAL_MS = Number(process.env.NEXUS_SPAN_FLUSH_MS || 250);
const MAX_BATCH = Number(process.env.NEXUS_SPAN_MAX_BATCH || 64);

// ---------------------------------------------------------------------------
// Exporter
// ---------------------------------------------------------------------------

function hrtimeToIso(hrtime) {
  // OTel 1.x exposes startTime as [seconds, nanoseconds]. Some versions
  // expose it as a method, and the nanosecond part may be a BigInt, so
  // both shapes are handled rather than assumed.
  //
  // The precision matters: `toISOString()` truncates to **milliseconds**,
  // and a server span and the client span it starts are typically less
  // than a millisecond apart. Truncating them to the same millisecond
  // destroys the ordering of the trace — the child would sort before its
  // parent — so microseconds are preserved.
  const value = typeof hrtime === 'function' ? hrtime() : hrtime;
  if (!Array.isArray(value) || value.length < 2) {
    return new Date().toISOString();
  }
  const seconds = Number(value[0]);
  const nanos = Number(value[1]);
  if (!Number.isFinite(seconds) || !Number.isFinite(nanos)) {
    return new Date().toISOString();
  }
  const date = new Date(seconds * 1000 + Math.floor(nanos / 1e6));
  const micros = Math.floor((nanos % 1000000) / 1000);
  return `${date.toISOString().slice(0, -1)}${String(micros).padStart(3, '0')}Z`;
}

/**
 * Convert an OTel duration to milliseconds, whatever shape it arrives in.
 *
 * The OpenTelemetry JS SDK has used three shapes for `span.duration`
 * across versions: an HrTime tuple `[seconds, nanoseconds]`, a method
 * returning nanoseconds, and a plain nanosecond count. This version uses
 * the tuple. Guessing wrong throws inside the exporter, and the SDK's
 * diagnostic logger swallows that error — so the exporter would look
 * healthy while exporting nothing at all.
 */
function toMilliseconds(value) {
  if (value === null || value === undefined) {
    return null;
  }

  let raw = value;
  if (typeof raw === 'function') {
    try {
      raw = raw();
    } catch (err) {
      return null;
    }
  }

  if (Array.isArray(raw)) {
    const seconds = Number(raw[0]);
    const nanos = Number(raw[1]);
    if (!Number.isFinite(seconds) || !Number.isFinite(nanos)) {
      return null;
    }
    if (seconds < 0) {
      // [-1, -1] is the SDK's "not ended yet" marker.
      return null;
    }
    return seconds * 1000 + nanos / 1e6;
  }

  const numeric = Number(raw);
  if (!Number.isFinite(numeric)) {
    return null;
  }
  // A bare number is a nanosecond count.
  return numeric / 1e6;
}

function spanDurationMs(span) {
  const ms = toMilliseconds(span.duration);
  return ms === null ? null : Number(ms.toFixed(3));
}

function spanToPayload(span) {
  const ctx = span.spanContext();
  const attributes = span.attributes || {};
  return {
    trace_id: ctx.traceId,
    span_id: ctx.spanId,
    parent_span_id: span.parentSpanId || null,
    service: SERVICE_NAME,
    name: span.name,
    kind: typeof span.kind === 'number' ? String(span.kind) : String(span.kind || 'INTERNAL'),
    start_time: hrtimeToIso(span.startTime),
    duration_ms: spanDurationMs(span),
    status_code: span.status?.code === SpanStatusCode.ERROR ? 'ERROR' : 'OK',
    status_message: span.status?.message || null,
    attributes,
  };
}

/**
 * Batches spans and posts them to the NEXUS ingest endpoint.
 *
 * A short flush window keeps the export off the request's critical path
 * without letting a lot of telemetry accumulate in memory. Spans still in
 * the buffer when the process is SIGKILLed are lost — so the exporter
 * counts what it dropped, and that counter is reported rather than
 * swallowed (ADR 0007).
 */
class NexusSpanExporter {
  constructor(url) {
    this.url = url;
    this.buffer = [];
    this.timer = null;
    this.dropped = 0;
    this.exported = 0;
    this.failed = 0;
  }

  export(spans, resultCallback) {
    for (const span of spans) {
      try {
        this.buffer.push(spanToPayload(span));
      } catch (err) {
        // Never let a conversion error pass silently. The SDK's default
        // diagnostic logger would swallow it and the exporter would look
        // healthy while exporting nothing.
        this.failed += 1;
        this.dropped += 1;
        console.error('[otel:error] span conversion failed:', err.message);
      }
    }
    if (this.buffer.length >= MAX_BATCH) {
      this.flush();
    } else {
      this.scheduleFlush();
    }
    resultCallback({ code: 0 });
  }

  scheduleFlush() {
    if (this.timer) {
      return;
    }
    this.timer = setTimeout(() => {
      this.timer = null;
      this.flush();
    }, FLUSH_INTERVAL_MS);
    if (this.timer.unref) {
      this.timer.unref();
    }
  }

  async flush() {
    if (this.buffer.length === 0) {
      return;
    }
    const batch = this.buffer.splice(0, this.buffer.length);
    try {
      const response = await fetch(`${this.url}/api/ingest/spans`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ spans: batch }),
      });
      if (!response.ok) {
        this.failed += batch.length;
        this.dropped += batch.length;
      } else {
        this.exported += batch.length;
      }
    } catch (err) {
      this.failed += batch.length;
      this.dropped += batch.length;
      console.error('[otel:error] span export failed:', err.message);
    }
  }

  async forceFlush() {
    await this.flush();
  }

  async shutdown() {
    if (this.timer) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    await this.flush();
  }
}

export const spanExporter = new NexusSpanExporter(INGRESS_URL);

// ---------------------------------------------------------------------------
// Provider
// ---------------------------------------------------------------------------

const provider = new NodeTracerProvider({
  resource: new Resource({
    [SemanticResourceAttributes.SERVICE_NAME]: SERVICE_NAME,
    [SemanticResourceAttributes.SERVICE_VERSION]: '2.0.0',
    'deployment.environment': process.env.NEXUS_ENV || 'local',
  }),
});

provider.addSpanProcessor(new SimpleSpanProcessor(spanExporter));
provider.register({ propagator: new W3CTraceContextPropagator() });

export const tracer = trace.getTracer('nexus-services', '2.0.0');
export { context, propagation, trace, SpanKind, SpanStatusCode };

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/**
 * Run `fn` inside a span, recording failures as span errors.
 *
 * @param {string} name span name
 * @param {object} attributes
 * @param {Function} fn receives the span
 */
export async function withSpan(name, attributes, fn) {
  const span = tracer.startSpan(name, { kind: SpanKind.INTERNAL, attributes });
  const ctx = trace.setSpan(context.active(), span);
  try {
    const result = await context.with(ctx, () => fn(span));
    span.setStatus({ code: SpanStatusCode.OK });
    return result;
  } catch (err) {
    span.setStatus({ code: SpanStatusCode.ERROR, message: err?.message || String(err) });
    span.recordException(err);
    throw err;
  } finally {
    span.end();
  }
}

/**
 * An instrumented `fetch`.
 *
 * The outgoing span is a child of the caller's span, and the W3C
 * `traceparent` header is injected into the request. This is the hop that
 * makes attribution possible: without it, the downstream service has no way
 * to know which request it was serving.
 */
export async function tracedFetch(name, url, options = {}) {
  return withSpan(name, { 'http.url': url, 'http.method': options.method || 'GET' }, async (span) => {
    const headers = { ...(options.headers || {}) };
    propagation.inject(context.active(), headers);

    const response = await fetch(url, { ...options, headers });
    span.setAttribute('http.status_code', response.status);
    span.setStatus({
      code: response.status >= 500 ? SpanStatusCode.ERROR : SpanStatusCode.OK,
    });
    return response;
  });
}

/**
 * The trace context of the request currently being handled.
 *
 * The HTTP server wrapper uses this to attach the incoming trace context to
 * the span it creates for the request.
 */
export function extractContext(headers) {
  return propagation.extract(context.active(), headers);
}

/**
 * Express middleware that turns every incoming request into a server span.
 *
 * The incoming `traceparent` is extracted, so a request that arrived
 * through the edge proxy joins the caller's trace rather than starting a
 * new one. The span is closed when the response finishes, and its status
 * records the HTTP outcome.
 *
 * @param {string} serviceName
 */
export function serverMiddleware(serviceName) {
  return (req, res, next) => {
    // Health checks and metric scrapes are not business requests. They are
    // generated by the container runtime every few seconds, and letting
    // them into the trace store would bury the traces that matter.
    if (req.path === '/health' || req.path === '/metrics') {
      next();
      return;
    }

    const parent = propagation.extract(context.active(), req.headers);
    const name = `${req.method} ${req.path}`;
    const span = tracer.startSpan(
      name,
      {
        kind: SpanKind.SERVER,
        attributes: {
          'http.method': req.method,
          'http.url': req.originalUrl || req.url,
          'http.route': req.route?.path || req.path,
          'server.address': serviceName,
        },
      },
      parent,
    );

    const ctx = trace.setSpan(context.active(), span);
    req.span = span;
    res.on('finish', () => {
      span.setAttribute('http.status_code', res.statusCode);
      span.setStatus({
        code: res.statusCode >= 500 ? SpanStatusCode.ERROR : SpanStatusCode.OK,
        message: res.statusCode >= 500 ? `HTTP ${res.statusCode}` : undefined,
      });
      span.end();
    });

    // The AsyncLocalStorage context manager keeps this context active for
    // the whole async handler, so any nested span or log is a child.
    context.with(ctx, () => next());
  };
}

/**
 * A `traceparent` header value for the current context, or null.
 *
 * Used by the edge proxy and by the workload generator to start a trace
 * that the whole chain can join.
 */
export function currentTraceparent() {
  const span = trace.getSpan(context.active());
  if (!span) {
    return null;
  }
  const carrier = {};
  propagation.inject(context.active(), carrier);
  return carrier.traceparent || null;
}

export async function shutdownTelemetry() {
  await provider.shutdown();
}
