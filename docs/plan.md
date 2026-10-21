# NEXUS Refactor Plan

**Status:** Phase 0 complete · 2026-10-22
**Baseline commit:** `2f4e871`
**Budget:** 21 working days (unchanged)

## Definition of done

| # | Milestone | Exit guarantee | Days |
| --- | --- | --- | --- |
| 0 | Baseline frozen | Audit written, claims labelled, characterisation tests exist and pass, `git` history has a baseline commit | 1 |
| 1 | Minimal stack boots | Postgres + Redis + pgvector + NEXUS API + Typer CLI start from a clean clone; Redpanda/Kafka/MongoDB/Qdrant are gone from the product path | 2 |
| 2 | Telemetry spine | traceparent propagation across every hop, structured logs, `spans`/`log_events`/`metric_samples` populated, baselines survive restart | 2 |
| 3 | End-to-end event path | A webhook creates a durable incident and a worker investigates it; the result is visible in `nexus incidents show` | 2 |
| 4 | Recovery demonstrated | Duplicate delivery, worker crash, Redis outage and Postgres outage are handled safely; no lost jobs, no duplicate incidents | 3 |
| 5 | Math and RAG validated | Diagnosis evaluated on held-out labels vs a rule-based baseline; Brier + ECE reported; every evidence item traceable to a source | 4 |
| 6 | Remediation guarded | Actions typed, authorised, auditable, independently verified; arbitrary command execution is impossible | 2 |
| 7 | Fault catalogue & eval | YAML scenarios across all six layers, compound scenarios, held-out split, CI-runnable | 3 |
| 8 | Release ready | Clean setup, green tests, honest benchmark report, ADRs, demo script, rewritten README | 2 |
| | | | **21** |

Phase 2 and 3 are split because the reliability work has two distinct
failure surfaces: getting a job into the system (Phase 3) and surviving
failures inside it (Phase 4).

## Phase 0 — Baseline and claim audit ✅

- [x] `git init` + baseline commit `2f4e871`
- [x] `docs/claims-audit.md` — every claim labelled; two indefensible claims identified
- [x] `docs/adr/` — 10 architecture decision records
- [x] `docs/cli-contract.md` — frozen operator interface
- [x] `tests/` — characterisation suite for the engine, datasets and CLI surface

## Phase 1 — Reduce and port

**In scope**
- Delete Redpanda, `kafkajs`, `aiokafka`, `kafka-js` topic declarations.
  Justified by `docs/claims-audit.md` §A1: there is no consumer, so this
  removes a cost and a false claim, not a capability.
  See [ADR 0002](adr/0002-redis-streams-over-redpanda.md).
- Delete MongoDB. Port the gateway to FastAPI + PostgreSQL, preserving the
  scrypt auth scheme and the Redis session semantics exactly
  ([ADR 0010](adr/0010-single-language-stack.md)). PostgreSQL becomes the
  only durable store ([ADR 0001](adr/0001-postgresql-is-source-of-truth.md)).
- Port the CLI to Typer, one command at a time, with the characterisation
  tests as the acceptance criterion. The command surface is frozen in
  `docs/cli-contract.md`.
- Add `pyproject.toml`, a real dependency set, and a `nexus` console entry
  point.
- Fix the Qdrant import-time coupling so the engine starts without a vector
  database (claim audit §A3). Qdrant itself is **kept** until pgvector
  passes an equivalence check on an expanded corpus (claim audit §G3).

**Out of scope** — no new capability. If the port starts adding features,
the port is wrong.

## Phase 2 — Telemetry spine

- W3C `traceparent` propagation across `order → inventory`, `order → payment`,
  `payment → redis`, and the NGINX hop (ADR 0007).
- OTel JS SDK in the fixture services, with a custom exporter to the NEXUS
  ingest endpoint.
- Structured log lines: `ts, level, service, trace_id, span_id, parent_span_id,
  request_id, event_code, duration_ms`. No secrets, no raw bodies.
- `spans`, `log_events`, `metric_samples` schema; bucketed metric samples at
  10 s with p50/p95/max.
- Robust baselines moved from RAM into `metric_samples`: median + MAD,
  EWMA, and a change-point detector. The three divergent z-score
  implementations are collapsed into one, in `nexus_core`.

## Phase 3 — End-to-end event path

- PostgreSQL schema: `incidents`, `evidence`, `diagnoses`, `outbox`,
  `processed_events`, `actions`, `approvals`, `audit_log`, `spans`,
  `log_events`, `metric_samples`, `knowledge_docs` (+`pgvector`).
- Transactional outbox (ADR 0003): incident + pending event in one
  transaction; a separate relay publishes to Redis Streams.
- Idempotency: `processed_events` primary key; `incidents` unique partial
  index on fingerprint for open incidents (ADR 0005).
- One worker process: claim → investigate → persist → acknowledge.

## Phase 4 — Recovery demonstrated

- Redis consumer groups with `XACK` after durable persistence.
- `XAUTOCLAIM` for pending-entry recovery after a worker dies.
- Bounded retries with exponential backoff; a durable dead-letter table
  plus a `nexus:jobs:dlq` stream.
- Leases with fencing tokens (`lease_epoch`) so a stale worker cannot
  overwrite a newer one ([ADR 0005](adr/0005-idempotent-workers.md)).
- LangGraph PostgreSQL checkpointer; the workflow resumes from a checkpoint
  rather than restarting
  ([ADR 0004](adr/0004-postgres-checkpointer.md)).
- Branching workflow: ambiguous → gather more evidence; missing runbook →
  report the knowledge gap; unsafe action → request human intervention.
- **Reliability scenarios** (also the Phase 7 scenarios):
  `duplicate-event-delivery`, `worker-crash-after-read`,
  `redis-outage-during-investigation`, `postgres-outage-during-write`,
  `stale-worker-overwrite`.

## Phase 5 — Math and RAG validated

- `nexus_core` extracted as a pure package: no Redis, no Postgres, no
  LangGraph, no HTTP, no LLM (ADR 0006).
- Explicit hypothesis space, explicit priors, explicit named likelihood
  models, noisy-OR combination over a fault→symptom chain for correlated
  symptoms.
- Evidence provenance on every item: source, timestamp, observed value,
  consuming model, log-likelihood contribution.
- Abstention when the top-two margin or total evidence weight is insufficient.
- Calibration harness: Brier score, expected calibration error, reliability
  diagram, abstention quality.
- Rule-based baseline engine for comparison (required deliverable).
- Synthetic generator producing labelled scenarios where **the label is not
  recoverable from the input** — the specific control whose absence made the
  baseline's 100 % accuracy possible.
- RAG: pgvector + Postgres full-text hybrid. Corpus expanded so Recall@5 is
  meaningful. Ablation with/without RAG. Qdrant retained until equivalence
  is demonstrated.

## Phase 6 — Remediation guarded

- Typed action catalogue, validated parameters, sandbox scope only
  (ADR 0008).
- Policy engine: permissions, approval requirement, reversibility.
- Approval flow with operator identity and an append-only audit trail.
- Executor with `action_id` uniqueness checked before the effect.
- Independent verification worker using signals distinct from the
  diagnosis inputs.

## Phase 7 — Fault catalogue and evaluation

- YAML catalogue across all six layers, with revert procedures and
  machine-checkable assertions (ADR 0009).
- Compound scenarios; the harness asserts the system returns to baseline
  between scenarios.
- Held-out split; ground truth structurally unavailable to the diagnosis
  path.
- Metrics: Top-1, Top-3, macro F1, Brier, ECE, abstention rate and quality,
  duplicate incident rate, recovery success rate, lost-job count, P50/P95
  latency, throughput, queue lag, MTTD/MTTR, cost.
- Load comparison at 1, 2 and 4 workers, reporting whether adding workers
  actually helped.

## Phase 8 — Release ready

- `demo.sh` (and a Windows equivalent) that runs the whole story from a
  clean environment.
- Benchmark report with every number labelled per `docs/claims-audit.md`.
- README rewritten so that no claim exceeds its evidence.
- ADR index.

---

## Risks

| Risk | Signal | Mitigation |
| --- | --- | --- |
| The port grows into a rewrite | New features appear in Phase 1 | Characterisation tests must stay green; no new capability in Phase 1 |
| The probabilistic engine does not beat the baseline | Held-out Top-1 is not better | Fall back to the rule-based engine and report the comparison honestly. A documented negative result is a better outcome than a fake number |
| Attribution cannot be achieved because a hop is uninstrumented | Missing parent spans in the trace tree | The trace-tree completeness check is an assertion in the fault harness, not a manual review |
| Fault scenarios contaminate each other | Scenario *N* fails only after *N-1* | Every scenario declares a revert; the harness asserts baseline restoration between runs |
| Adding workers does not improve throughput | P95 flat or worse at 4 workers | Reported honestly in the load benchmark; the bottleneck is identified (DB, provider, or lock contention) |

## Explicitly out of scope

Production hardening, multi-host deployment, RBAC beyond the single-operator
model, LLM-authored investigation narratives, and any form of real
remediation against a non-sandbox environment.
