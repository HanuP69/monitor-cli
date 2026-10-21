# ADR 0005 — Idempotent workers, leases with fencing tokens

**Status:** Accepted · 2026-10-22
**Milestone:** Phase 3 — Reliable pipeline

## Context

Redis Streams gives **at-least-once** delivery. This is not a limitation to
work around; it is the property that makes crash recovery possible. A worker
that reads a message and dies before acknowledging it will have that message
redelivered.

Redelivery is not the only source of duplicates. The outbox relay can
re-publish a message if it crashes between `XADD` and the `UPDATE`
([ADR 0003](0003-transactional-outbox.md)). A monitoring daemon can report the
same anomaly twice. Two workers can race on the same incident.

And "duplicate incident" is not merely a tidiness problem. If remediation is
idempotent by accident rather than by design, a duplicated job means a
duplicated `docker restart`, a duplicated rollback, or a duplicated payment.

## Decision

**Every event carries a stable id. Every state transition is a conditional
update. Work that must be leased uses an expiry and a fencing token.**

### 1. Identity

- **Event id** — a UUID v7 generated at the point of observation, before
  anything is published. It is the same value as the `outbox.id` and is
  carried in the Redis message's `id` field.
- **Incident fingerprint** — a deterministic hash of
  `(service, fault_class, rounded_time_bucket)`. Used to deduplicate
  *observations* of the same condition, so ten probes of one broken service
  produce one incident, not ten.

### 2. Deduplication

| Table | Constraint | Effect |
| --- | --- | --- |
| `outbox` | `PRIMARY KEY (id)` | A relay cannot publish the same row twice |
| `processed_events` | `PRIMARY KEY (event_id)` | A worker claims an event once, ever |
| `incidents` | `UNIQUE (fingerprint) WHERE status NOT IN ('RESOLVED','CLOSED')` | One open incident per condition |

A worker inserts into `processed_events` **in the same transaction** as its
state change. If the insert conflicts, the worker aborts and acknowledges the
message — the work was already done.

### 3. Leases with fencing

Long-running work (the investigation itself) is leased:

```sql
UPDATE incidents
   SET lease_owner = :worker,
       lease_expires_at = now() + interval '30 seconds',
       lease_epoch = lease_epoch + 1     -- fencing token
 WHERE id = :incident
   AND (lease_expires_at IS NULL OR lease_expires_at < now());
```

`lease_epoch` increments on every acquisition and is a **fencing token**. A
worker must present its epoch on every write:

```sql
UPDATE incidents SET status = 'DIAGNOSED', ...
 WHERE id = :incident AND lease_epoch = :my_epoch;
```

If a worker stalls past its lease, is killed, and another worker acquires the
lease (epoch 2), the original worker's write with epoch 1 affects **zero
rows**. A stale worker can never overwrite a newer worker's result.

### 4. Remediation is separately idempotent

Independently of delivery, every operator action has an `action_id` derived
from `(incident_id, action_type, attempt_number)`. The executor writes the
`action_id` to a table with a unique constraint **before** performing the
effect. A duplicate execution attempt is rejected by the database, not by
application logic.

## Consequences

**Positive**
- The interview demo becomes truthful: kill the worker holding the message,
  and the next claimer resumes the *same* incident rather than creating a
  second one.
- Duplicate delivery becomes a test case rather than a production surprise.
- Stale-worker corruption is structurally impossible, not merely unlikely.

**Negative**
- Every state transition needs a conditional `WHERE` clause. More verbose,
  and mistakes here are silent (zero rows affected is not an error).
  Mitigation: the worker treats "zero rows affected" as "someone else won" and
  exits quietly, and a test asserts this.
- Lease renewal needs a heartbeat, and a heartbeat needs a clock. Mitigation:
  leases are short (30 s) and renewed by a background task, and the demo
  kills workers on purpose, so the lease-expiry path is exercised constantly
  rather than rarely.

**Rejected alternatives**
- *Trust the worker to be idempotent.* The demo explicitly kills workers.
- *Use Redis locks.* Locks without fencing tokens allow a paused-then-resumed
  process to write over a newer owner — the classic stale-writer bug.
- *Exactly-once via the broker.* Redis Streams has no exactly-once mode, and
  even where it exists the guarantee ends at the broker boundary, not across
  the database write.

---

## What was built (Phase 3)

### The ordering that matters

```
claim -> investigate -> persist (durably) -> acknowledge
```

The acknowledgement comes **last**, and only after the result has been
committed to PostgreSQL. If the worker dies at any point before the ack,
the message is redelivered and the work is redone. That is at-least-once
delivery, and it is safe because the investigation is read-only, the write
is idempotent, and the fencing token stops a slow worker from overwriting
a newer one.

Acknowledging before persisting would be exactly backwards: the job would
be gone and the incident would never be investigated, and nothing would
report it.

### The idempotency marker

The outbox id travels with the message and is inserted into
`processed_events` **in the same transaction** as the diagnosis:

```sql
BEGIN;
  INSERT INTO processed_events (event_id, incident_id, worker)
  VALUES (...) ON CONFLICT (event_id) DO NOTHING;   -- 0 rows => already done
  UPDATE incidents SET status = 'DIAGNOSED' ... WHERE id = ? AND lease_epoch = ?;
  INSERT INTO diagnoses ...;
  INSERT INTO evidence ...;
COMMIT;
```

A duplicate delivery finds the row already there, does nothing, and
acknowledges. The `ON CONFLICT DO NOTHING` returning zero rows is the
signal, so the check is in the database rather than in a read-then-write
race.

### The fencing token in practice

```python
epoch = self.acquire_lease(conn, incident_id)   # lease_epoch + 1
result = investigate(incident)                   # may take a while
self.persist(incident_id, event_id, epoch, result)
```

and `persist` ends with:

```sql
UPDATE incidents SET status = 'DIAGNOSED' WHERE id = ? AND lease_epoch = ?
```

If the lease was taken over while the investigation was running, that
statement affects **zero rows**, the transaction is rolled back — so the
idempotency marker is not committed for work that was not done — and the
stale result is discarded.

### The relay

`nexus/relay.py` claims unpublished rows with `FOR UPDATE SKIP LOCKED` and
a short lease on `available_at`, publishes them to `nexus:jobs`, and marks
them published. A crash between the publish and the mark means the row is
published again, which is absorbed by the worker's idempotency.
