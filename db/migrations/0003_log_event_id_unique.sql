-- Migration 0003: make the log-event unique index usable by ON CONFLICT.
--
-- Migration 0002 created a *partial* unique index:
--
--     CREATE UNIQUE INDEX ... ON log_events (event_id) WHERE event_id IS NOT NULL
--
-- PostgreSQL's `ON CONFLICT (event_id) DO NOTHING` cannot infer a partial
-- index unless the statement repeats the index predicate, so the ingest
-- path failed with "there is no unique or exclusion constraint matching
-- the ON CONFLICT specification".
--
-- A plain unique index on a nullable column has the same effect — NULLs are
-- distinct in a unique index — and it can be inferred.

DROP INDEX IF EXISTS log_events_event_id_idx;

CREATE UNIQUE INDEX IF NOT EXISTS log_events_event_id_idx
    ON log_events (event_id);
