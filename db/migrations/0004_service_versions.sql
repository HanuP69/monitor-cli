
ALTER TABLE services
    ADD COLUMN IF NOT EXISTS version TEXT;

ALTER TABLE services
    ADD COLUMN IF NOT EXISTS previous_version TEXT;

ALTER TABLE incidents
    ADD COLUMN IF NOT EXISTS remediation_state TEXT;

CREATE INDEX IF NOT EXISTS incidents_remediation_idx
    ON incidents (remediation_state)
    WHERE remediation_state IS NOT NULL;
