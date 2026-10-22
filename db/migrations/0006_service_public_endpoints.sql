-- Migration 0006: record the published address as well as the in-network one.
--
-- The service registry is read by two audiences that live in different
-- places:
--
--   * the executor, the verifier and the monitor run *inside* the compose
--     network, where a service is `payment-service:3002`;
--   * the fault injector and the operator's CLI run on the *host*, where the
--     same service is `127.0.0.1:3002`.
--
-- One column cannot serve both. `host`/`port` stay the in-network address;
-- `public_host`/`public_port` are the published one.

ALTER TABLE services
    ADD COLUMN IF NOT EXISTS public_host TEXT;

ALTER TABLE services
    ADD COLUMN IF NOT EXISTS public_port INTEGER;
