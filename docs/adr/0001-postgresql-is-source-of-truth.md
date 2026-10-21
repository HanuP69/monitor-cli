# ADR 0001 — PostgreSQL is the single source of truth for durable state

**Status:** Accepted · 2026-10-22
**Milestone:** Phase 3 — Reliable pipeline

## Context

The baseline (`2f4e871`) splits durable state across two databases with no
transactional relationship between them: MongoDB (incidents, users, service
registry, events — `backend/gateway/models.js`) and in-process Python dicts
(metric history — `agent-engine/agents.py:11`).

Two concrete failures follow:

1. **Baseline loss.** Metric history lives in RAM. A restart resets every
   baseline, so the z-score at `math_engine.py:4` is computed against a cold
   start and returns `0.0, current, variance_floor, False` for the first
   three samples. An incident arriving in that window is invisible.
2. **Non-determinism under replication.** With more than one worker process,
   each worker keeps a *different* baseline for the same metric. The same
   telemetry yields different diagnoses depending on which worker happened to
   receive it. This makes the system untestable and the demo unreproducible.

There is also a third, subtler issue: `backend/gateway/routes/incidents.js:137`
exposes `POST /:id/diagnosis`, but nothing in the repository calls it. The
engine diagnoses and the store never hears about it.

## Decision

**PostgreSQL owns all durable NEXUS state, and it is the only store that
does.**

| Data | Owner | Retention |
| --- | --- | --- |
| Incidents (business state, status, severity, timeline) | `incidents` | Permanent |
| Evidence items with provenance | `evidence` | Permanent, attached to incident |
| Diagnosis results, candidates, calibration metadata | `diagnoses` | Permanent |
| Pending events awaiting publication | `outbox` | Until published, then pruned |
| Operator actions / approvals / audit trail | `actions`, `audit_log` | Permanent, append-only |
| Spans and structured log events | `spans`, `log_events` | Time-windowed (default 7 days) |
| Metric samples (bucketed) | `metric_samples` | Time-windowed (default 30 days) |
| Runbooks and postmortems | `knowledge_docs` + `pgvector` | Permanent |
| Workflow position (which node, iteration count) | LangGraph checkpointer | Until investigation closes |
| Job delivery, consumer groups, pending entries | Redis Streams | Transient by design |

MongoDB is removed. Redis is **not** a source of truth — it holds sessions,
stream entries, and in-flight leases only, all of which are reconstructible
from PostgreSQL.

## Consequences

**Positive**
- One transaction can atomically create an incident *and* record the pending
  event (see [ADR 0003](0003-transactional-outbox.md)). This is impossible
  across Mongo + Kafka.
- Baselines survive restarts and are shared by all workers, so diagnosis
  becomes deterministic and reproducible.
- The incident ledger and the diagnosis are finally connected: the engine
  writes to the same store the CLI reads.
- A single backup/restore story.

**Negative**
- PostgreSQL now carries the write load of telemetry ingestion. Mitigation:
  bucketed metric samples (default 10 s buckets, not per-request rows) and
  batched span inserts.
- Redis session state is now split from user state, so a Redis flush logs
  operators out but loses nothing else.

**Rejected alternatives**
- *Keep MongoDB for incidents, add Postgres alongside.* Two stores, two
  dialects, no cross-store transaction. The incident→event atomicity that
  motivates the whole redesign would be unimplementable.
- *Redis as the primary store.* Redis Streams is not a queryable relational
  store; incident timelines, evidence joins and calibration queries all
  require relational semantics.
