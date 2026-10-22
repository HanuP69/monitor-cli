-- Migration 0004: record the deployed version of each service.
--
-- The `rollback_sandbox_deployment` action needs to know what it would be
-- rolling back *to*. Without a recorded version there is no deployment
-- history to roll back to, and the action must be refused rather than
-- silently degraded into something else.

ALTER TABLE services
    ADD COLUMN IF NOT EXISTS version TEXT;

ALTER TABLE services
    ADD COLUMN IF NOT EXISTS previous_version TEXT;

-- The incident's status once an action has been executed but not yet
-- verified. A separate state, because "we ran something" and "the system
-- recovered" are different claims and only the second one resolves an
-- incident.
ALTER TABLE incidents
    ADD COLUMN IF NOT EXISTS remediation_state TEXT;

CREATE INDEX IF NOT EXISTS incidents_remediation_idx
    ON incidents (remediation_state)
    WHERE remediation_state IS NOT NULL;
