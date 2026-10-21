-- ============================================================================
-- NEXUS PostgreSQL schema
-- ============================================================================
-- ADR 0001: PostgreSQL is the single source of truth for durable state.
--
-- Apply with:  python -m nexus.db migrate
--
-- The schema is idempotent. The pgvector-dependent objects are wrapped in
-- markers so the schema can be applied to a plain PostgreSQL instance (the
-- vector objects are then skipped and recorded as degraded, see
-- `nexus.db.vector_available`).
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ---------------------------------------------------------------------------
-- Enumerated domains
-- ---------------------------------------------------------------------------
-- Status vocabularies are stored as TEXT with CHECK constraints rather than
-- PostgreSQL ENUM types: adding a value to an ENUM requires a migration and
-- an exclusive lock, which is the wrong trade for a value set that will
-- grow during development.

-- ---------------------------------------------------------------------------
-- Operators and services
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS users (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email         TEXT        NOT NULL UNIQUE,
    password_hash TEXT        NOT NULL,
    salt          TEXT        NOT NULL,
    name          TEXT        NOT NULL,
    role          TEXT        NOT NULL DEFAULT 'OPERATOR'
                  CHECK (role IN ('ADMIN', 'OPERATOR', 'VIEWER')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS services (
    id                TEXT PRIMARY KEY,
    name              TEXT        NOT NULL,
    type              TEXT        NOT NULL DEFAULT 'service',
    status            TEXT        NOT NULL DEFAULT 'HEALTHY'
                      CHECK (status IN ('HEALTHY', 'DEGRADED', 'UNHEALTHY', 'DOWN')),
    dependencies      TEXT[]      NOT NULL DEFAULT '{}',
    container         TEXT,
    metrics_path      TEXT,
    last_health_check TIMESTAMPTZ,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS services_status_idx ON services (status);

-- ---------------------------------------------------------------------------
-- Incidents  (business state)
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS incidents (
    id            TEXT PRIMARY KEY,
    fingerprint   TEXT,
    service       TEXT        NOT NULL,
    severity      TEXT        NOT NULL DEFAULT 'MEDIUM'
                  CHECK (severity IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    status        TEXT        NOT NULL DEFAULT 'DETECTED'
                  CHECK (status IN ('DETECTED', 'INVESTIGATING', 'DIAGNOSED',
                                    'AWAITING_APPROVAL', 'RECOVERING',
                                    'RESOLVED', 'ESCALATED', 'CLOSED')),
    detected_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at   TIMESTAMPTZ,
    summary       TEXT,

    -- Lease with a fencing token. lease_epoch increments on every
    -- acquisition; a stale worker presenting an old epoch cannot write.
    -- (ADR 0005)
    lease_owner       TEXT,
    lease_expires_at  TIMESTAMPTZ,
    lease_epoch       BIGINT      NOT NULL DEFAULT 0,

    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One open incident per condition. Closed incidents may repeat the
-- fingerprint; open ones may not. This is the constraint that makes
-- "duplicate incident rate" structurally impossible rather than merely
-- unlikely. (ADR 0005)
CREATE UNIQUE INDEX IF NOT EXISTS incidents_one_open_per_fingerprint
    ON incidents (fingerprint)
    WHERE fingerprint IS NOT NULL
      AND status NOT IN ('RESOLVED', 'CLOSED');

CREATE INDEX IF NOT EXISTS incidents_status_detected_idx
    ON incidents (status, detected_at DESC);
CREATE INDEX IF NOT EXISTS incidents_service_idx ON incidents (service);

CREATE TABLE IF NOT EXISTS incident_timeline (
    id          BIGSERIAL PRIMARY KEY,
    incident_id TEXT        NOT NULL REFERENCES incidents (id) ON DELETE CASCADE,
    at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    event       TEXT        NOT NULL,
    detail      TEXT
);

CREATE INDEX IF NOT EXISTS incident_timeline_incident_idx
    ON incident_timeline (incident_id, at);

-- ---------------------------------------------------------------------------
-- Evidence  (provenance-bearing)
-- ---------------------------------------------------------------------------
-- Every row records where the observation came from, when it was observed,
-- what the observed value was, and — after the engine has run — how much
-- log-likelihood it contributed and which model consumed it.
-- (ADR 0006)

CREATE TABLE IF NOT EXISTS evidence (
    id               BIGSERIAL PRIMARY KEY,
    incident_id      TEXT        NOT NULL REFERENCES incidents (id) ON DELETE CASCADE,
    kind             TEXT        NOT NULL
                     CHECK (kind IN ('metric', 'log', 'trace', 'dependency',
                                     'historical', 'deployment', 'container')),
    source           TEXT        NOT NULL,
    observed_at      TIMESTAMPTZ NOT NULL,
    observed_value   NUMERIC,
    baseline_value   NUMERIC,
    unit             TEXT,
    payload          JSONB       NOT NULL DEFAULT '{}'::jsonb,

    -- Filled in by the diagnosis engine.
    consumed_by      TEXT,
    log_likelihood   NUMERIC,
    likelihood_ratio NUMERIC,
    note             TEXT,

    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS evidence_incident_idx ON evidence (incident_id, kind);

-- ---------------------------------------------------------------------------
-- Diagnoses
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS diagnoses (
    id                BIGSERIAL PRIMARY KEY,
    incident_id       TEXT        NOT NULL REFERENCES incidents (id) ON DELETE CASCADE,
    engine_version    TEXT        NOT NULL,
    method            TEXT        NOT NULL,

    root_cause        TEXT,
    abstained         BOOLEAN     NOT NULL DEFAULT FALSE,
    abstain_reason    TEXT,
    confidence        NUMERIC,
    margin            NUMERIC,

    -- The explicit hypothesis space the posterior is defined over, the
    -- priors used, and the resulting posterior. (ADR 0006)
    hypothesis_space  JSONB       NOT NULL DEFAULT '[]'::jsonb,
    priors            JSONB       NOT NULL DEFAULT '{}'::jsonb,
    candidates        JSONB       NOT NULL DEFAULT '{}'::jsonb,
    calibration       JSONB,
    explanation       TEXT,

    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS diagnoses_incident_idx ON diagnoses (incident_id, created_at DESC);

-- ---------------------------------------------------------------------------
-- Outbox  (transactional outbox — ADR 0003)
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS outbox (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    aggregate_type TEXT        NOT NULL,
    aggregate_id   TEXT        NOT NULL,
    topic          TEXT        NOT NULL,
    payload        JSONB       NOT NULL,
    attempts       INTEGER     NOT NULL DEFAULT 0,
    available_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at   TIMESTAMPTZ,
    last_error     TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS outbox_unpublished_idx
    ON outbox (available_at, id)
    WHERE published_at IS NULL;

-- ---------------------------------------------------------------------------
-- Idempotency
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS processed_events (
    event_id     TEXT PRIMARY KEY,
    incident_id  TEXT,
    worker       TEXT,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS dead_letters (
    id           BIGSERIAL PRIMARY KEY,
    event_id     TEXT,
    incident_id  TEXT,
    stream       TEXT,
    payload      JSONB       NOT NULL DEFAULT '{}'::jsonb,
    attempts     INTEGER     NOT NULL DEFAULT 0,
    last_error   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- Actions, approvals, audit
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS actions (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    action_id    TEXT        NOT NULL UNIQUE,
    incident_id  TEXT        NOT NULL REFERENCES incidents (id) ON DELETE CASCADE,
    action_name  TEXT        NOT NULL
                 CHECK (action_name IN ('restart_sandbox_service',
                                        'rollback_sandbox_deployment',
                                        'collect_additional_evidence')),
    parameters   JSONB       NOT NULL DEFAULT '{}'::jsonb,
    status       TEXT        NOT NULL DEFAULT 'PROPOSED'
                 CHECK (status IN ('PROPOSED', 'PENDING_APPROVAL', 'APPROVED',
                                   'REJECTED', 'EXECUTING', 'EXECUTED',
                                   'VERIFIED', 'FAILED', 'ROLLED_BACK')),
    proposed_by  TEXT,
    approved_by  TEXT,
    approved_at  TIMESTAMPTZ,
    executed_at  TIMESTAMPTZ,
    verified_at  TIMESTAMPTZ,
    verification JSONB,
    attempt      INTEGER     NOT NULL DEFAULT 1,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS actions_incident_idx ON actions (incident_id);
CREATE INDEX IF NOT EXISTS actions_status_idx ON actions (status);

CREATE TABLE IF NOT EXISTS approvals (
    id         BIGSERIAL PRIMARY KEY,
    action_id  TEXT        NOT NULL REFERENCES actions (action_id) ON DELETE CASCADE,
    operator   TEXT        NOT NULL,
    decision   TEXT        NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED')),
    reason     TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit_log (
    id         BIGSERIAL PRIMARY KEY,
    actor      TEXT,
    action     TEXT        NOT NULL,
    target     TEXT,
    detail     JSONB       NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS audit_log_target_idx ON audit_log (target, created_at DESC);

-- ---------------------------------------------------------------------------
-- Telemetry
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS spans (
    trace_id       TEXT        NOT NULL,
    span_id        TEXT        NOT NULL,
    parent_span_id TEXT,
    service        TEXT        NOT NULL,
    name           TEXT        NOT NULL,
    kind           TEXT,
    start_time     TIMESTAMPTZ NOT NULL,
    duration_ms    NUMERIC,
    status_code    TEXT,
    status_message TEXT,
    attributes     JSONB       NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (trace_id, span_id)
);

CREATE INDEX IF NOT EXISTS spans_trace_start_idx ON spans (trace_id, start_time);
CREATE INDEX IF NOT EXISTS spans_service_start_idx ON spans (service, start_time DESC);

CREATE TABLE IF NOT EXISTS log_events (
    id         BIGSERIAL PRIMARY KEY,
    ts         TIMESTAMPTZ NOT NULL,
    level      TEXT        NOT NULL,
    service    TEXT        NOT NULL,
    trace_id   TEXT,
    span_id    TEXT,
    request_id TEXT,
    event_code TEXT,
    message    TEXT        NOT NULL,
    fields     JSONB       NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS log_events_trace_idx
    ON log_events (trace_id, ts) WHERE trace_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS log_events_ts_idx ON log_events (ts DESC);

-- Bucketed metric series. The bucket p50 series is what robust baselines
-- (median + MAD) are computed over; raw per-request detail belongs in
-- `spans`, not here.
CREATE TABLE IF NOT EXISTS metric_samples (
    id      BIGSERIAL PRIMARY KEY,
    service TEXT        NOT NULL,
    metric  TEXT        NOT NULL,
    bucket  TIMESTAMPTZ NOT NULL,
    count   INTEGER     NOT NULL DEFAULT 1,
    min     NUMERIC,
    max     NUMERIC,
    mean    NUMERIC,
    p50     NUMERIC,
    p95     NUMERIC
);

CREATE UNIQUE INDEX IF NOT EXISTS metric_samples_bucket_idx
    ON metric_samples (service, metric, bucket);

-- ---------------------------------------------------------------------------
-- Knowledge base (ADR 0001: pgvector replaces Qdrant)
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS knowledge_docs (
    id          TEXT PRIMARY KEY,
    title       TEXT        NOT NULL,
    doc_type    TEXT        NOT NULL DEFAULT 'runbook'
                CHECK (doc_type IN ('runbook', 'postmortem', 'architecture')),
    path        TEXT        NOT NULL,
    content     TEXT        NOT NULL,
    metadata    JSONB       NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS knowledge_docs_type_idx ON knowledge_docs (doc_type);

-- Full-text search. Requires no extension, so it lives in the core schema.
CREATE INDEX IF NOT EXISTS knowledge_docs_fts_idx
    ON knowledge_docs
    USING GIN (to_tsvector('english', content));

-- +nexus:vector-begin
-- pgvector. If the extension is unavailable these statements are skipped and
-- the deployment is recorded as running without semantic retrieval — the
-- system must still detect and diagnose (README: the architectural
-- principle).
ALTER TABLE knowledge_docs
    ADD COLUMN IF NOT EXISTS embedding vector(384);

CREATE INDEX IF NOT EXISTS knowledge_docs_vec_idx
    ON knowledge_docs
    USING hnsw (embedding vector_cosine_ops);

-- +nexus:vector-end

-- ---------------------------------------------------------------------------
-- Schema metadata
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS schema_migrations (
    version    TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
