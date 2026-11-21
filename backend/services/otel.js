

import { context, diag, DiagLogLevel, propagation, trace, SpanKind, SpanStatusCode } from '@opentelemetry/api';
import { W3CTraceContextPropagator } from '@opentelemetry/core';
import { Resource } from '@opentelemetry/resources';
import { SemanticResourceAttributes } from '@opentelemetry/semantic-conventions';
import { NodeTracerProvider, SimpleSpanProcessor } from '@opentelemetry/sdk-trace-node';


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


function hrtimeToIso(hrtime) {
  
  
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
      
      return null;
    }
    return seconds * 1000 + nanos / 1e6;
  }

  const numeric = Number(raw);
  if (!Number.isFinite(numeric)) {
    return null;
  }
  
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


export function extractContext(headers) {
  return propagation.extract(context.active(), headers);
}


export function serverMiddleware(serviceName) {
  return (req, res, next) => {
    
    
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

    
    context.with(ctx, () => next());
  };
}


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
