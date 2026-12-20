# Architecture Decision Records

Every significant architectural decision in NEXUS is recorded here. Each ADR
states the context that forced the decision, the decision itself, and the
consequences — including the consequences we do not like.

| # | Decision | Status | Milestone |
| --- | --- | --- | --- |
| [0001](0001-postgresql-is-source-of-truth.md) | PostgreSQL is the single source of truth for durable state | Accepted | Phase 3 |
| [0002](0002-redis-streams-over-redpanda.md) | Redis Streams replaces Redpanda for job delivery | Accepted | Phase 3 |
| [0003](0003-transactional-outbox.md) | Transactional outbox for incident creation | Accepted | Phase 3 |
| [0004](0004-postgres-checkpointer.md) | LangGraph checkpointer owns workflow state; PostgreSQL owns business state | Accepted | Phase 4 |
| [0005](0005-idempotent-workers.md) | Idempotent workers, leases with fencing tokens | Accepted | Phase 4 |
| [0006](0006-pure-math-engine.md) | The diagnosis engine is a pure Python package | Accepted | Phase 5 |
| [0007](0007-tracing-substrate.md) | W3C traceparent propagation with a Postgres spans table | Accepted | Phase 2 |
| [0008](0008-typed-action-catalogue.md) | Typed action catalogue; no arbitrary command execution | Accepted | Phase 6 |
| [0009](0009-fault-catalogue.md) | The fault catalogue is data, with machine-checkable ground truth | Superseded | Phase 7 |
| [0010](0010-single-language-stack.md) | One language: FastAPI + Postgres replaces the Node gateway, Typer replaces the Node CLI | Accepted | Phase 1 |

## Format

```markdown
# ADR NNNN — Title

**Status:** Accepted | Superseded by ADR NNNN | Deprecated
**Milestone:** Phase N

## Context
What forced the decision. Facts with file:line references.

## Decision
What we are doing.

## Consequences
### Positive
### Negative
### Rejected alternatives
```

## Rules

1. An ADR is written **before** the work it governs, and amended (never
   silently rewritten) if the decision changes. A superseding ADR is linked
   from the one it replaces.
2. "Rejected alternatives" is mandatory. A decision without stated
   alternatives is not a decision, it is a preference.
3. "Negative" consequences are mandatory. If a decision has no downside we
   have not understood it yet.
4. `tests/test_repo_inventory.py::test_no_adr_is_orphaned` fails if an ADR
   is not referenced from the plan or the claims audit, and
   `::test_every_adr_has_the_required_sections` fails if the format above is
   not followed.
