# ADR 0004 — LangGraph checkpointer owns workflow state; PostgreSQL owns business state

**Status:** Accepted · 2026-10-22
**Milestone:** Phase 3 — Reliable pipeline

## Context

The baseline workflow (`agent-engine/graph.py:64-80`) is a linear chain —
`collect → metric_agent → log_agent → dep_agent → synthesize → END` — compiled
without a checkpointer. It has no branching, no retry semantics, and no
resumability. If the process dies during `synthesize`, the whole
investigation is lost.

The target workflow must branch: an ambiguous diagnosis should gather more
evidence; a missing runbook should report a knowledge gap; an unsafe action
should stop and request human intervention. Branching plus long-running
human-in-the-loop approval means the workflow will be suspended for minutes or
hours — far longer than a worker's lifetime.

The failure mode to avoid is a restarted worker *re-running the whole
investigation from scratch*, re-firing alerts, and re-executing remediation
that already ran.

## Decision

**Use LangGraph's PostgreSQL checkpointer for workflow position. Keep incident
business state exclusively in PostgreSQL tables that NEXUS owns.**

The separation:

| Question | Answered by | Table |
| --- | --- | --- |
| "Which node is the workflow on?" | LangGraph checkpointer | `checkpoints`, `checkpoint_writes`, `checkpoint_blobs` (managed) |
| "How many evidence-gathering rounds have we done?" | LangGraph checkpointer | same |
| "Is this incident resolved?" | NEXUS | `incidents.status` |
| "What did we conclude?" | NEXUS | `diagnoses` |
| "Has the remediation already executed?" | NEXUS | `actions` (`executed_at`, `action_id`) |
| "Has a human approved this?" | NEXUS | `approvals` |

**The two are never mixed.** The graph state carries only what is needed to
resume execution — incident id, collected evidence, candidate hypotheses,
round counter, and pointers. It does not carry incident status, and it does
not carry the source of truth for anything that must survive an audit.

## Consequences

**Positive**
- A killed worker resumes from its last checkpoint rather than restarting the
  investigation.
- The workflow can suspend on a human approval and resume days later.
- Business state remains queryable with plain SQL, so the CLI, the benchmark
  harness and the postmortem generator all read the same tables.

**Negative**
- Two stores must be written, so consistency between them is a concern. We
  accept this deliberately: the checkpointer is *workflow* state, and the
  business tables are written by the same node transition that writes the
  checkpoint, in one transaction where the node makes no external calls.
- LangGraph's Postgres checkpointer requires the `checkpoint_ns` /
  `checkpoint_id` pair to be keyed by incident, so incident ids must be
  stable and unique for the lifetime of the investigation.

**Guardrail:** the investigation is keyed by incident id. If an incident is
re-detected while an investigation is open, the *second* detection must not
create a second investigation. This is enforced by a unique partial index on
`incidents (fingerprint) WHERE status NOT IN ('RESOLVED','CLOSED')` plus a
conditional update, not by the checkpointer.

**Rejected alternatives**
- *Store business state in the graph state.* The graph state is not
  queryable, not auditable, and is version-coupled to LangGraph internals.
- *No checkpointer; make investigations restartable.* Re-running an
  investigation after a crash re-executes side effects. Given that one of
  those side effects is remediation, this is not acceptable.
- *Redis-backed checkpointer.* Redis is not durable-by-default; it would
  reintroduce the "restart loses state" failure the redesign is fixing.

---

## What was built (Phase 4)

`nexus/workflow.py` is a LangGraph graph checkpointed in PostgreSQL through
`langgraph-checkpoint-postgres`. The checkpointer's tables are
`checkpoints`, `checkpoint_writes`, `checkpoint_blobs` and
`checkpoint_migrations`.

### Resume, not restart

The distinction is the whole point, and it is easy to get wrong:

```python
# WRONG — this starts a NEW pass through the graph. The `collect` node runs
# again, and because the evidence channel accumulates, the incident ends up
# with two rounds of evidence for one investigation.
graph.invoke(initial_state, config)

# RIGHT — continue from the checkpoint. Nothing already done is redone.
graph.invoke(None, config)
```

`workflow.run()` chooses between them by asking the checkpointer whether a
checkpoint already exists for the thread. The thread id is the incident id,
so a second investigation of the same incident continues the first one.

### The branches

| Outcome | Meaning | Next node |
| --- | --- | --- |
| `ambiguous` | the top two hypotheses are too close to separate | `gather_more` |
| `knowledge_gap` | the cause has no runbook in the knowledge base | `report_gap` |
| `diagnosed` | the cause is clear and actionable | `propose` |

The order matters: ambiguity is checked first, because gathering more
evidence is cheap and may resolve what would otherwise be reported as a
gap.

### What the checkpointer stores

The checkpoint holds the *work*: the symptoms, the accumulated evidence,
the topology, the candidate posteriors, the round counter and the notes.
It does **not** hold the incident status, the diagnosis row, or anything
else that lives in a NEXUS table — those are written by the worker in its
own transaction, so the two stores cannot disagree about what happened.
