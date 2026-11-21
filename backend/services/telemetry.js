

import crypto from 'crypto';
import { context, trace } from './otel.js';

const SERVICE_NAME = process.env.SERVICE_NAME || 'unknown-service';
const INGRESS_URL = process.env.NEXUS_INGEST_URL || 'http://localhost:8000';
const LOG_FLUSH_MS = Number(process.env.NEXUS_LOG_FLUSH_MS || 500);
const METRIC_FLUSH_MS = Number(process.env.NEXUS_METRIC_FLUSH_MS || 2000);
const METRIC_BUCKET_SECONDS = Number(process.env.NEXUS_METRIC_BUCKET_SECONDS || 10);
const MAX_BATCH = 200;


let logBuffer = [];
let logTimer = null;
let droppedLogs = 0;
let droppedSpans = 0;

function scheduleLogFlush() {
  if (logTimer) {
    return;
  }
  logTimer = setTimeout(() => {
    logTimer = null;
    flushLogs();
  }, LOG_FLUSH_MS);
  if (logTimer.unref) {
    logTimer.unref();
  }
}

async function flushLogs() {
  if (logBuffer.length === 0) {
    return;
  }
  const batch = logBuffer.splice(0, logBuffer.length);
  try {
    const response = await fetch(`${INGRESS_URL}/api/ingest/logs`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ events: batch }),
    });
    if (!response.ok) {
      droppedLogs += batch.length;
    }
  } catch (err) {
    droppedLogs += batch.length;
  }
}


const metricBuckets = new Map(); 
let metricTimer = null;

function bucketStart(timestampMs) {
  const width = METRIC_BUCKET_SECONDS * 1000;
  return Math.floor(timestampMs / width) * width;
}

function recordMetric(service, metric, value) {
  const now = Date.now();
  const key = `${service}|${metric}|${bucketStart(now)}`;
  let entry = metricBuckets.get(key);
  if (!entry) {
    entry = { service, metric, bucket: bucketStart(now), values: [] };
    metricBuckets.set(key, entry);
  }
  entry.values.push(value);
}

function percentile(values, q) {
  if (values.length === 0) {
    return 0;
  }
  const sorted = [...values].sort((a, b) => a - b);
  const position = q * (sorted.length - 1);
  const lower = Math.floor(position);
  const upper = Math.ceil(position);
  if (lower === upper) {
    return sorted[lower];
  }
  const weight = position - lower;
  return sorted[lower] * (1 - weight) + sorted[upper] * weight;
}

function scheduleMetricFlush() {
  if (metricTimer) {
    return;
  }
  metricTimer = setTimeout(() => {
    metricTimer = null;
    flushMetrics();
  }, METRIC_FLUSH_MS);
  if (metricTimer.unref) {
    metricTimer.unref();
  }
}

async function flushMetrics() {
  if (metricBuckets.size === 0) {
    return;
  }
  const samples = [];
  for (const [key, entry] of metricBuckets.entries()) {
    metricBuckets.delete(key);
    const values = entry.values;
    const total = values.reduce((sum, v) => sum + v, 0);
    samples.push({
      service: entry.service,
      metric: entry.metric,
      bucket: new Date(entry.bucket).toISOString(),
      count: values.length,
      min: Math.min(...values),
      max: Math.max(...values),
      mean: total / values.length,
      p50: percentile(values, 0.5),
      p95: percentile(values, 0.95),
    });
  }
  try {
    await fetch(`${INGRESS_URL}/api/ingest/metrics`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ samples }),
    });
  } catch (err) {
    
    droppedSpans += samples.length;
  }
}


function currentContext() {
  const span = trace.getSpan(context.active());
  if (!span) {
    return { trace_id: null, span_id: null };
  }
  const ctx = span.spanContext();
  return { trace_id: ctx.traceId, span_id: ctx.spanId };
}

function emit(level, eventCode, message, fields = {}) {
  const { trace_id, span_id } = currentContext();
  const record = {
    event_id: crypto.randomUUID(),
    ts: new Date().toISOString(),
    level,
    service: SERVICE_NAME,
    trace_id,
    span_id,
    request_id: fields.request_id || null,
    event_code: eventCode,
    message,
    fields,
  };

  if (logBuffer.length >= MAX_BATCH) {
    droppedLogs += 1;
  } else {
    logBuffer.push(record);
  }
  scheduleLogFlush();

  
  process.stdout.write(JSON.stringify(record) + '\n');
}


export async function publishMetric(serviceName, metrics) {
  const now = Date.now();
  for (const [name, value] of Object.entries(metrics)) {
    if (typeof value === 'number' && Number.isFinite(value)) {
      recordMetric(serviceName, name, value);
    }
  }
  scheduleMetricFlush();
}


export async function publishSystemEvent(serviceName, type, message, payload = {}) {
  emit('WARN', type, message, payload);
}


export async function publishError(eventCode, message, fields = {}) {
  emit('ERROR', eventCode, message, fields);
}


export async function flushTelemetry() {
  await Promise.all([flushLogs(), flushMetrics()]);
  return { dropped_logs: droppedLogs, dropped_metric_buckets: droppedSpans };
}
