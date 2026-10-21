# ADR 0002 — Redis Streams replaces Redpanda for job delivery

**Status:** Accepted · 2026-10-22
**Milestone:** Phase 3 — Reliable pipeline

## Context

The baseline declares Redpanda in `docker-compose.yml:24-49` and declares
`aiokafka>=0.10.0` in `agent-engine/requirements.txt:9`. **No consumer exists
anywhere in the repository.** `backend/services/telemetry.js` publishes to
topics `metric-events` and `system-events`, and those topics are read by
nobody.

So the current architecture pays the full operational cost of a Kafka cluster
(≈350 MB RSS minimum, plus a controller) to deliver zero messages. It is a
component that is *declared* but not *used* — which is worse than absent,
because the README diagram (`README.md:44-47`) asserts a pipeline that does
not exist.

Meanwhile the actual data path is `cli/src/commands/monitor.js:82` polling
`/metrics` over HTTP and `monitor.js:284` POSTing to `/triage`.

Redis is already a required dependency (`backend/gateway/redis.js`) and is
already in `docker-compose.yml:15-22`.

## Decision

**Use Redis Streams as the job-delivery bus. Remove Redpanda, `kafkajs` and
`aiokafka`.**

- Stream: `nexus:jobs`
- Consumer group: `nexus-investigators`
- Message ID: the `outbox` row UUID, giving at-least-once delivery with a
  natural idempotency key
- Acknowledgement: `XACK` only after the investigation has been durably
  persisted
- Dead letter: `nexus:jobs:dlq`, plus a durable `dead_letters` table so a
  dead-lettered job survives a Redis flush

Redis Streams is chosen over a dedicated broker because the requirement is
*at-least-once delivery with consumer groups and pending-entry recovery*,
which Redis Streams provides natively, and because the deployment target is a
single-host local environment where a three-node Kafka cluster is a liability
rather than an asset.

## Consequences

**Positive**
- Compose drops from 4 services to 3 (Postgres, Redis, Nexus).
- Consumer groups, `XAUTOCLAIM`, pending-entry lists and `XACK` give us the
  worker-recovery primitive the demo needs, with no extra infrastructure.
- One dependency (Redis) now serves sessions, delivery and leases.

**Negative**
- Redis Streams is not a general-purpose log. If NEXUS ever needs
  cross-cluster replication, replay by offset across a long window, or
  exactly-once semantics beyond idempotent writes, Kafka becomes the better
  choice. **This ADR must be revisited if NEXUS moves to multi-host.**
- Delivery ordering is per-stream, not per-key. Incidents are therefore
  processed concurrently by design; correctness must come from database
  conditional updates ([ADR 0004](0004-postgres-checkpointer.md)), not from
  ordering.

**Rejected alternatives**
- *Keep Redpanda.* A Kafka broker with no consumer. It provides zero
  capability today and costs a container, a volume, and a false claim in the
  architecture diagram.
- *RabbitMQ.* Correct semantics, but a fifth service for no capability Redis
  Streams does not already provide here.
- *PostgreSQL `LISTEN`/`NOTIFY`.* Not durable, no consumer groups, lost
  messages on reconnect.
- *Database polling on the `outbox` table only.* This was the status quo
  proposal in some designs; it works but has no pending-entry concept, so
  "a worker died holding a job" and "no worker ever claimed the job" become
  indistinguishable.
