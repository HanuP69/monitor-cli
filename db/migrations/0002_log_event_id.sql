
ALTER TABLE log_events
    ADD COLUMN IF NOT EXISTS event_id TEXT;

UPDATE log_events
   SET event_id = 'legacy-' || id::text
 WHERE event_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS log_events_event_id_idx
    ON log_events (event_id)
    WHERE event_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS log_events_service_ts_idx
    ON log_events (service, ts DESC);
