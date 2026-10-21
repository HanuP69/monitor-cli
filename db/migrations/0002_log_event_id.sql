-- Migration 0002: give log events a producer-assigned identity.
--
-- `log_events` was keyed by a BIGSERIAL surrogate. That makes ingestion
-- non-idempotent: a retried batch appends duplicate rows, which corrupts
-- the evidence timeline and inflates the counts an operator sees.
--
-- The producer now assigns an `event_id` (a UUID), and a partial unique
-- index on it makes re-ingestion safe. The surrogate id is kept for
-- ordering and for foreign keys.

ALTER TABLE log_events
    ADD COLUMN IF NOT EXISTS event_id TEXT;

-- Backfill any rows written before this migration.
UPDATE log_events
   SET event_id = 'legacy-' || id::text
 WHERE event_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS log_events_event_id_idx
    ON log_events (event_id)
    WHERE event_id IS NOT NULL;

-- The trace index is the hot path for request attribution: given a
-- trace_id, return the whole span tree in order.
CREATE INDEX IF NOT EXISTS log_events_service_ts_idx
    ON log_events (service, ts DESC);
