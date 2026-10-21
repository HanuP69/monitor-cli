/**
 * Structured telemetry for the workload fixtures.
 *
 * This module used to publish metric snapshots to Redpanda. Nothing ever
 * consumed them: the agent engine had no Kafka consumer, and the monitor
 * scrapes `/metrics` over HTTP. Kafka was therefore a write-only cost and a
 * false claim in the architecture diagram (docs/claims-audit.md §A1).
 *
 * Redpanda and `kafkajs` were removed in Phase 1 (ADR 0002). What remains is
 * the seam: the services emit one structured JSON record per sampling
 * interval, on stdout, which is exactly what the NEXUS ingest path will
 * consume in Phase 2 (ADR 0007).
 *
 * Fields follow the NEXUS log schema: ts, level, service, event_code and a
 * flat `fields` object. No secrets, no request bodies.
 */

const SERVICE_NAME = process.env.SERVICE_NAME || 'unknown';

function emit(level, eventCode, fields = {}) {
  const record = {
    ts: new Date().toISOString(),
    level,
    service: SERVICE_NAME,
    event_code: eventCode,
    fields,
  };
  process.stdout.write(JSON.stringify(record) + '\n');
}

/**
 * Emit a periodic metric snapshot.
 * @param {string} serviceName
 * @param {Record<string, number>} metrics
 */
export async function publishMetric(serviceName, metrics) {
  emit('INFO', 'metric_sample', { ...metrics });
}

/**
 * Emit a discrete system event.
 * @param {string} serviceName
 * @param {string} type
 * @param {string} message
 * @param {Record<string, unknown>} payload
 */
export async function publishSystemEvent(serviceName, type, message, payload = {}) {
  emit('WARN', type, { message, ...payload });
}

/**
 * Emit a structured error event.
 * @param {string} eventCode
 * @param {string} message
 * @param {Record<string, unknown>} fields
 */
export async function publishError(eventCode, message, fields = {}) {
  emit('ERROR', eventCode, { message, ...fields });
}
