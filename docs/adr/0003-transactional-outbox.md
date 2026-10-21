# ADR 0003 — Transactional outbox for incident creation

**Status:** Accepted · 2026-10-22
**Milestone:** Phase 3 — Reliable pipeline

## Context

The failure mode this prevents is specific and silent:

> PostgreSQL commits the incident. The subsequent publish to Redis Streams
> fails (Redis restarting, network blip, OOM). The incident exists, is
> visible in the CLI, and is **never investigated**. No error is raised,
> because the two steps were not one step.

This is the classic dual-write problem. In the baseline it is not even
hypothetical — the equivalent write is simply missing: `monitor.js:284`
POSTs to `/triage` and discards the result, so a committed incident and its
diagnosis have no transactional relationship at all.

The mirror-image failure also matters: publish first, then commit. A consumer
can pick up the job and begin investigating an incident that then fails to
commit, producing an investigation of a phantom.

## Decision

**The incident record and the pending-event record are written in a single
PostgreSQL transaction. A separate relay process publishes to Redis Streams
and marks the outbox row published.**

```
BEGIN;
  INSERT INTO incidents (...) VALUES (...);          -- business state
  INSERT INTO outbox (id, aggregate_type, aggregate_id, topic, payload)
         VALUES (:uuid, 'incident', :incident_id, 'nexus:jobs', :payload);
COMMIT;
```

The relay then:

```sql
-- claim a batch
SELECT id, topic, payload FROM outbox
 WHERE published_at IS NULL AND available_at <= now()
 ORDER BY id
 FOR UPDATE SKIP LOCKED LIMIT :batch;

-- publish to Redis, then mark published (in its own txn)
XADD nexus:jobs * id <outbox.id> ...
UPDATE outbox SET published_at = now() WHERE id = :id;
```

## Consequences

**Positive**
- An incident cannot exist without a corresponding job. Guaranteed by
  construction, not by retry logic.
- Publish failure is recoverable: the outbox row stays unpublished and the
  relay retries. Nothing is lost.
- The `outbox` table is also the audit trail of *what was published when*,
  which the reliability benchmark needs to compute "lost job count".

**Negative**
- The relay is a second moving part that must be supervised. It must also be
  idempotent: if it crashes between `XADD` and the `UPDATE`, the row is
  re-published. This is safe **only** because the message id equals the
  outbox id and workers deduplicate on it ([ADR 0005](0005-idempotent-workers.md)).
- At-least-once, not exactly-once. Every consumer must be idempotent.
- Polling the outbox adds latency. Mitigated by a short poll interval (250 ms)
  plus `LISTEN`/`NOTIFY` as a wake-up hint — with polling retained as the
  correctness path.

**Rejected alternatives**
- *Publish to Redis, then commit the incident.* Creates phantom
  investigations; rejected.
- *Best-effort publish with a compensating repair job.* Two code paths to
  reason about, and the repair job is exactly the relay above with extra
  steps.
- *Dual-write with a reconciliation loop.* Reconciliation is harder to prove
  correct than not needing it.
