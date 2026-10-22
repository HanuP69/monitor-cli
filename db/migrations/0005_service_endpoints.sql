-- Migration 0005: give each service the address the verifier reads it at.
--
-- The independent verifier reads a component's health and metrics directly.
-- It needs to know where the component is, and the registry was only
-- storing the container name.

ALTER TABLE services
    ADD COLUMN IF NOT EXISTS host TEXT;

ALTER TABLE services
    ADD COLUMN IF NOT EXISTS port INTEGER;
