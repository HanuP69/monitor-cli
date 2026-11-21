
DROP INDEX IF EXISTS log_events_event_id_idx;

CREATE UNIQUE INDEX IF NOT EXISTS log_events_event_id_idx
    ON log_events (event_id);
