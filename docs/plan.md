# NEXUS Refactor Plan

**Historical implementation plan** · 2026-10-22

> The YAML fault catalogue, load and reliability benchmarks, and generated
> runbook experiments described below have been retired. See the
> [current CLI](cli-contract.md) and [cleanup report](cleanup-report.md).

**Baseline commit:** `2f4e871`
**Budget:** 21 working days (unchanged)

## Definition of done

| # | Milestone | Exit guarantee | Days | State |
| --- | --- | --- | --- | --- |
| 0 | Baseline frozen | Audit written, claims labelled, characterisation tests exist and pass, `git` history has a baseline commit | 1 | ✅ |
| 1 | Minimal stack boots | Postgres + Redis + pgvector + NEXUS API + Typer CLI start from a clean clone; Redpanda/Kafka/MongoDB/Qdrant are gone from the product path | 2 | ✅ |
| 2 | Telemetry spine | traceparent propagation across every hop, structured logs, `spans`/`log_events`/`metric_samples` populated, baselines survive restart | 2 | ✅ |
| 3 | End-to-end event path | A webhook creates a durable incident and a worker investigates it; the result is visible in `nexus incidents show` | 2 | ✅ |
| 4 | Recovery demonstrated | Duplicate delivery, worker crash, Redis outage and Postgres outage are handled safely; no lost jobs, no duplicate incidents | 3 | OK |
| 5 | Math and RAG validated | Diagnosis evaluated on held-out labels vs a rule-based baseline; Brier + ECE reported; every evidence item traceable to a source | 4 | OK |
| 6 | Remediation guarded | Actions typed, authorised, auditable, independently verified; arbitrary command execution is impossible | 2 | OK |
| 7 | Fault catalogue & eval | YAML scenarios across all six layers, compound scenarios, held-out split, CI-runnable | 3 | OK |
| 8 | Release ready | Clean setup, green tests, honest benchmark report, ADRs, demo script, rewritten README | 2 | |
| | | | **21** | |

Phase 2 and 3 are split because the reliability work has two distinct
failure surfaces: getting a job into the system (Phase 3) and surviving
failures inside it (Phase 4).

## Phase 0 — Baseline and claim audit ✅

- [x] `git init` + baseline commit `2f4e871`
- [x] `docs/claims-audit.md` — every claim labelled; two indefensible claims identified
- [x] `docs/adr/` — 10 architecture decision records
- [x] `docs/cli-contract.md` — frozen operator interface
- [x] `tests/` — characterisation suite for the engine, datasets and CLI surface

## Phase 1 — Reduce and port ✅

**Delivered**
- **Removed** Redpanda, `kafkajs`, `aiokafka`, MongoDB, Mongoose, the
  Node.js gateway and the Node.js CLI. Justified by
  `docs/claims-audit.md` §A1 and §R2: Kafka was write-only, and the engine
  never wrote to the ledger the gateway served.
  See [ADR 0002](adr/0002-redis-streams-over-redpanda.md).
- **PostgreSQL is the single source of truth** ([ADR 0001](adr/0001-postgresql-is-source-of-truth.md)).
  `db/schema.sql` defines 17 tables: incidents, evidence with provenance,
  diagnoses, outbox, processed_events, dead_letters, actions, approvals,
  audit_log, spans, log_events, metric_samples, knowledge_docs, services,
  users and the migration ledger. `pgvector` is optional — the schema
  degrades to full-text search when the extension is absent, and says so.
- **FastAPI replaces the Express gateway** ([ADR 0010](adr/0010-single-language-stack.md)).
  The scrypt password scheme and the 24 h sliding Redis session are
  preserved bit-for-bit, so existing operator accounts still authenticate.
- **Typer replaces the Commander CLI.** Every baseline command survives:
  `auth register|login|logout|whoami`, `status`, `incidents`,
  `triage`, `stress`, `evaluate`, `replay`, `monitor`.
- **The transactional outbox is live** ([ADR 0003](adr/0003-transactional-outbox.md)).
  `POST /api/incidents` commits the incident *and* its pending event in one
  transaction. Verified by `tests/test_api_integration.py`: a rejected
  duplicate leaves neither row behind.
- **The evaluation harness now refuses to lie.** `nexus evaluate` reads
  provenance from `datasets/MANIFEST.json`, prints it, and runs a **leakage
  detector** that refuses to present an accuracy as a headline result when
  the label is recoverable from the input features.
- **The headline claim was reproduced and refuted.**
  `scripts/audit/reproduce_baseline_claim.py` replays the baseline's own
  evaluation path and shows **8/250 = 3.2 %**, not 100 %. Three of the five
  label classes were structurally unreachable. See
  `docs/claims-audit.md` §1.1.
- `nexus up` boots the whole stack from a clean clone, waits for health,
  applies the schema and seeds the topology.

**Still open in this phase**
- `agent-engine/` is retained as the transitional diagnosis adapter. It is
  removed in Phase 5, when `nexus_core` implements the same interface with
  a calibrated posterior.
- The workload fixtures emit structured JSON but are not yet instrumented
  for trace propagation. That is Phase 2.

**Out of scope** — no new capability. If the port starts adding features,
the port is wrong.

## Phase 2 — Telemetry spine ✅

**Delivered**
- **Trace context propagates across every hop**, verified end to end by
  `tests/test_trace_propagation.py`: client → NGINX → order-service →
  inventory-service, and order-service → payment-service → Redis. The root
  server span's parent is the span id the *caller* put in the
  `traceparent` header, which is the assertion that proves the edge did not
  start a fresh trace.
- **The real OpenTelemetry SDK, our own exporter.** `@opentelemetry/api`
  plus `sdk-trace-node`, with a custom `SpanExporter` that writes into
  PostgreSQL. No collector, no Jaeger, no Tempo
  ([ADR 0007](adr/0007-tracing-substrate.md)).
- **NGINX is the edge**, with JSON access logs carrying the request id, the
  traceparent and the upstream status separately — so the log can tell a
  502 *at* the edge from a 502 *because of* the edge.
- **A durable metric series.** The workload fixtures push bucketed samples
  to `metric_samples`; the monitoring daemon reads it to seed its baseline.
  Exactly one writer per table.
- **One canonical implementation of the statistics**, in `nexus_core`:
  robust median + MAD baselines, EWMA with Shewhart-EWMA control limits,
  CUSUM change-point detection, and the canonical z-score. The three
  divergent copies from the baseline are gone (two of them die with
  `agent-engine` in Phase 5).
- **A z-score alone is no longer an anomaly.** The detector requires a
  material absolute deviation as well, which fixes the baseline's habit of
  turning a 30 % deviation on a flat signal into a 6-sigma anomaly.
- **Baselines survive a restart**, because they are seeded from
  `metric_samples` rather than held in process memory.
- **`nexus traces <trace-id>`** renders the request path as a tree.

**Lessons recorded**
- The OpenTelemetry SDK's default diagnostic logger **discards everything**.
  An exporter that threw on every span looked perfectly healthy while
  exporting nothing — the exact failure mode this project exists to
  detect. The fixtures now install a real diagnostic logger and the
  exporter reports conversion failures loudly. See
  `docs/claims-audit.md` §6.
- `span.duration` has been three different shapes across OpenTelemetry JS
  versions (an HrTime tuple, a method returning nanoseconds, and a plain
  nanosecond count). Guessing wrong throws inside the exporter, and the SDK
  swallows it. The conversion is now defensive and the shape is asserted.

**Still open**
- The workload fixtures emit structured logs but only on error paths; a
  normal request produces no log event. Phase 4's investigation worker
  needs request-level log evidence for every request it examines.
- The database hop is instrumented at the Redis client, not at the
  PostgreSQL client, because the fixtures do not talk to PostgreSQL yet.
  That changes when the services gain a real database dependency.

## Phase 3 — End-to-end event path ✅

**Delivered**
- **The outbox relay** (`nexus/relay.py`) — a separate process that moves
  committed events into Redis Streams. It is separate from the API on
  purpose: the API must stay responsive, and the relay may block on a
  database or a broker for as long as it likes. Rows are claimed with
  `FOR UPDATE SKIP LOCKED` and a short lease, so two relays will not
  publish the same row concurrently.
- **The investigation worker** (`nexus/worker.py`) — claims a job,
  investigates it, persists the result, and **only then acknowledges it**.
  The ordering is the whole point: acknowledging first would mean the job
  is gone and the incident is never investigated, and nothing reports it.
- **Idempotent consumption.** The outbox id travels with the message and
  is written to `processed_events` **in the same transaction** as the
  diagnosis. A duplicate delivery finds the row, does nothing, and
  acknowledges.
- **Leases with a fencing token.** `lease_epoch` increments on every
  acquisition and every write presents the epoch it was given. A worker
  whose lease expired writes **zero rows**, and discards its result.
- **The investigation** (`nexus/investigation.py`) gathers evidence with
  provenance — symptoms, the dependency graph from the service registry,
  the durable metric series, and the **candidate trigger requests** from
  the trace store — then runs the diagnosis over it.
- **The diagnosis engine moved into `nexus_core`** (ADR 0006). The move was
  behaviour-preserving, and that is *asserted*:
  `tests/test_core_diagnosis.py` runs both implementations over the same
  inputs and requires identical output. The product image no longer ships
  the legacy `agent-engine` directory.
- **The topology now comes from the service registry**, not from a file.
  The hypothesis space is the registry's graph, so there is one source of
  truth for the dependency structure (ADR 0001).

**Verified end to end**

```
incident created -> outbox row -> relay -> Redis Streams -> worker
  -> evidence gathered -> diagnosis -> persisted -> acknowledged
```

`nexus incidents show INC-1042` renders the timeline, the evidence matrix
with provenance, the ranked hypotheses with their posteriors, and the
candidate trigger requests with their trace ids.

**Lessons recorded**
- **The investigation must not read back its own output.** The symptoms and
  the investigation's evidence live in the same table, so the investigator
  re-wrote the symptoms it read, and the table grew on every pass. The
  symptoms are now marked `symptom:<service>` and are read back, but not
  re-written.
- **A build that reports success can ship the wrong code.** Each compose
  service with its own `build:` gets its own derived image name, so
  `docker compose build api` rebuilt only the API and left the worker
  running the previous build. The API, the relay and the worker now share
  one image explicitly.
- **A stale `build/` in the build context does the same thing.** setuptools
  skips copying sources whose target is newer, so a stale `build/lib`
  produced an image that lacked recent changes. `build/` and `*.egg-info/`
  are now excluded by `.dockerignore`.

**Still open**
- The investigation workflow is a plain function call. Phase 4 replaces it
  with the LangGraph graph: branching, checkpointed resume, and the
  human-approval suspension point.
- Crash recovery, `XAUTOCLAIM` and the dead-letter path are implemented
  but not yet demonstrated under failure. That is Phase 4's job.

## Phase 4 - Recovery demonstrated (DONE)

**Delivered**
- **Pending-entry recovery with `XAUTOCLAIM`.** A worker reclaims the jobs
  abandoned by a dead consumer once they have been idle for longer than the
  timeout. The distinction matters: *redelivery* happens because a consumer
  asked again; *recovery* happens because the previous owner stopped
  asking - which is what a killed worker looks like from the group's point
  of view.
- **The LangGraph workflow, checkpointed in PostgreSQL**
  ([ADR 0004](adr/0004-postgres-checkpointer.md)). The thread id is the
  incident id, so a re-run **resumes** from the checkpoint rather than
  starting a new pass. The distinction is not cosmetic: passing a fresh
  input would re-run the `collect` node, and because the evidence channel
  accumulates, the incident would end up with two rounds of evidence for
  one investigation - and an action proposed twice.
- **Three branches, and they are genuinely different outcomes:**
  * *ambiguous* -> gather more evidence over a wider window and look again;
  * *knowledge gap* -> the cause has no runbook, so report that the system
    does not know how to handle it;
  * *diagnosed* -> propose a typed action from the catalogue.
- **The typed action catalogue** ([ADR 0008](adr/0008-typed-action-catalogue.md)).
  Three actions, typed parameters, validated in one place. Consequential
  actions require human approval, and the incident moves to
  `AWAITING_APPROVAL`. Nothing executes a string.
- **Knowledge retrieval** over PostgreSQL full-text, with a *cause* versus
  *service* distinction: a document that merely mentions a service is not a
  runbook for a cause.
- **Six reliability scenarios** that inject a failure and then *measure*
  what the system did about it. Every one passes. The leases and the
  fencing token that make them safe are in
  [ADR 0005](adr/0005-idempotent-workers.md).

```
$ nexus chaos test --suite reliability
  worker-crash-after-read            PASSED
  worker-crash-after-persist         PASSED
  duplicate-event-delivery           PASSED
  stale-worker-overwrite             PASSED
  redis-outage-during-investigation  PASSED
  postgres-outage-during-write       PASSED
```

**The headline demonstration**

`worker-crash-after-read` kills a worker in the instant it has read a job,
before doing any work on it:

```
[PASS] the crashed worker left the job unacknowledged        observed=1
[PASS] the job was not investigated by the crashed worker     observed=0
[PASS] another worker reclaimed the abandoned job              observed=1
[PASS] the recovered job was investigated exactly once         observed=1
[PASS] the job was acknowledged after recovery                observed=0
```

`worker-crash-after-persist` kills it in the other window - after the
result is durable but before the job is acknowledged - and the redelivery
must be a **no-op**: one diagnosis, not two.

**Lessons recorded**
- **A scenario that races a background process proves nothing.** The
  standing relay published the target's job between the incident being
  raised and the stream being drained, and the drain ate it. The drain now
  happens *before* the incident is raised, and the outage scenarios stop
  the standing relay as well.
- **Two identifiers, and conflating them makes a check silently report
  zero.** The outbox id (a UUID) travels in the message *fields*; the
  stream message id is generated by Redis and is what the pending list
  contains.
- **`redis-py`'s `xautoclaim` returns a list, not a tuple.** Checking
  `isinstance(result, tuple)` sent the whole three-element result into a
  message-pair unpacking, which failed on the first message.
- **The connection pool outlives the database.** After PostgreSQL is
  restarted, the pool's connections point at a server that no longer
  exists, and `psycopg_pool` spends its reconnect timeout waiting for them
  instead of opening new ones. `db.reset_pool()` exists for that.

**Still open**
- The human-approval branch records the proposal and moves the incident to
  `AWAITING_APPROVAL`, but nothing executes the action. The executor, the
  approval gate and the independent verification are Phase 6.
- The workflow does not yet *suspend* on approval - it records the state
  and returns. A true suspension point comes with the executor.

## Phase 5 - Math and RAG validated (DONE)

**Delivered**
- **A real probabilistic engine** (`nexus_core/engine.py`), replacing the
  inherited softmax. It has an explicit hypothesis space, explicit priors,
  a named likelihood model, correlation handling, and an abstention option.
  It is pure: no database, no Redis, no HTTP.
- **The correlation problem, handled explicitly.** Evidence is grouped **by
  the component that produced it**, because two symptoms on one component
  have a common cause and multiplying them inflates the evidence. Across
  components the correlation is *explained* rather than assumed: the
  registry direction is what says a hypothesis can account for which
  component's symptoms.
- **The magnitude model.** A hypothesis that cannot explain a large
  deviation gets almost no credit for it. This is what the inherited engine
  lacked entirely, and it is why the inherited engine scored 3.2 % on its
  own benchmark.
- **A synthetic generator** (`nexus_core/generator.py`) whose labels are
  **not recoverable from the input**: the metric names are generic, and
  identifying the cause requires the topology.
- **The full metric suite**: Top-1, Top-3, macro F1, Brier score, expected
  calibration error, a reliability diagram, and abstention quality.
- **The corpus expanded** from 10 documents to 37, so recall@5 is a
  measurement rather than an artefact of a ten-document corpus.
- **Retrieval wired into the diagnosis**, and an ablation that measures
  what it is worth.

**The comparison** (600 generated scenarios, half of them held out on a
different generator seed):

| amplification | legacy_softmax | rule_based | bayesian_topological |
| --- | --- | --- | --- |
| 0.0 | 94.7 % | 88.3 % | **99.7 %** |
| 0.3 | 94.3 % | 76.7 % | **99.7 %** |
| 0.6 | 94.0 % | 72.7 % | **99.7 %** |

| engine | Brier | ECE |
| --- | --- | --- |
| legacy_softmax | 0.082 - 0.097 | 0.022 - 0.029 |
| rule_based | 0.489 - 0.550 | 0.278 - 0.434 |
| bayesian_topological | **0.006** | **0.012** |

**Amplification** is the fraction of scenarios where a victim's symptom
looks *worse* than the cause's - which is what queueing and retry storms
really do. The magnitude heuristic collapses as it rises (88 % -> 73 %);
the causal model does not move (99.7 % throughout). That gap **is** the
value of the topology.

**Calibration is where the baseline really loses.** Its fixed 0.8
confidence gives an expected calibration error of up to 0.43. An
uncalibrated confidence is worse than none, because it invites automation.

**The checks that make the result credible**
- *Metric-name leakage*: a memorising lookup over the metric-name signature
  scores **26.9 %** on the held-out half. The label is not in the input.
- *Renaming invariance*: with **every component renamed to an opaque
  identifier**, the engine still identifies **99.7 %** of the causes. It is
  reasoning about the structure, not memorising the names.
- *Sensitivity*: scaling the assumed distributions by +/-20 % and +/-40 %
  leaves the accuracy unchanged.

**Retrieval, and what it is worth**

| metric | value |
| --- | --- |
| corpus | 37 documents |
| recall@5 for the right document | 71.0 % (chance 13.5 %) |
| recall@5 for the right *fault* | **100 %** |
| diagnosis without retrieval | 99.7 % |
| diagnosis with retrieval | **100 %** |

The corpus identifies the *failure pattern*; the topology identifies the
*component*. Asking each mechanism a question it is good at is what makes
them work together.

**Lessons recorded**
- **The signature metric upgrade was initially applied backwards**, and it
  cost 29 points of accuracy. Promoting a downstream relation to "self"
  gives the *upstream* hypothesis more credit for the source's symptom.
  The correct move is the opposite one: the source's own diagnostic
  symptom is not explained by its dependency.
- **Naive RAG integration manufactures certainty.** Injecting each
  retrieved document as evidence attributed to the component the document
  was about made the diagnosis **20 points worse**: the retrieval returns
  documents for several components, and every false attribution becomes a
  false piece of evidence. The correct integration contributes the failure
  *pattern*, not a component.
- **The query design was measured, not assumed.** Adding the affected
  component names to the query roughly halves the fault accuracy
  (97 % -> 38 %), because it pulls the retrieval towards documents about
  those components, which are often about the wrong fault. The component
  names alone score 0 % - the topology document mentions every component,
  so it always wins.
- **The generator had to be fixed before the engine could be judged.** It
  gave the source and the victims the same metrics, so no symptom could
  distinguish them and the task was solvable by magnitude alone. Faults now
  have *primary* (diagnostic, at the source) and *secondary* (generic,
  downstream) metrics.
- **The first version of the engine ignored the magnitude entirely**, so a
  component with z=3.1 counted as much as one with z=12.7 - and it lost
  to the baseline 75.8 % to 91.5 %.

**What this does and does not show**

It shows that the causal model beats a magnitude heuristic on data whose
labels are not recoverable from the input, and that the gap widens as the
magnitude stops being informative.

It does **not** show anything about the real world. The generator and the
engine share a causal assumption - that a symptom degrades as it travels
up a dependency chain - so this is a controlled experiment on that
assumption rather than evidence about it. The sensitivity analysis exists
precisely to show how much of the result depends on the parameterisation.

**Still open**
- The priors are uniform because there is no incident base-rate data yet.
  The mechanism for a measured prior exists; the data does not.
- The evaluation is entirely synthetic. The external RCAEval data still has
  an unfixed `cases.parquet` dependency and an unrecorded licence
  (`docs/claims-audit.md` §1.3).

## Phase 6 - Remediation guarded (DONE)

**Delivered**
- **The policy engine** (`nexus/policy.py`), separate from both the
  diagnosis that *proposes* and the executor that *performs*. It checks,
  in order of severity:
  1. the action is in the catalogue;
  2. the environment is a sandbox;
  3. the target container is in scope;
  4. the parameters validate;
  5. the operator's role may approve this action.
- **The sandbox boundary is a subtraction, not an addition.** Setting
  `NEXUS_ENVIRONMENT=production` does not enable more actions - it
  *removes* them. There is no production execution path in this codebase.
- **The executor** (`nexus/executor.py`) claims an action atomically
  *before* the effect:
  `UPDATE actions SET status='EXECUTING' WHERE action_id=%s AND status IN
  ('APPROVED','PROPOSED')`. A second attempt affects zero rows and is
  refused. **At most once** is the right trade for remediation: a missed
  retry is recoverable by a human, a duplicated side effect is not.
- **Independent verification** (`nexus/verify.py`). The verifier reads the
  affected component **directly** - its health and metrics endpoints - and
  does not consult the diagnosis, the evidence table, or the symptom
  records. The incident moves to `RESOLVED` only when an independent check
  observes that the breaching metrics are back within tolerance.
- **An append-only audit trail.** Every policy check, approval, refusal,
  execution and verification is recorded.
- **`nexus actions list|show|approve|reject|execute|verify`** and
  `nexus incidents verify <id>`.

**The demonstrated flow**

```
ACTION     : 46e6668811106e74 restart_sandbox_service PENDING_APPROVAL
--- approve ---
status     : APPROVED | approved_by: admin@nexus.io
--- execute (at most once) ---
status     : EXECUTED
outcome    : {"ok": true, "command": "POST http://payment-service:3002/admin/restart",
               "effect": "restart", "duration_ms": 2031.9}
--- execute again (must be refused) ---
refused    : the action is 'EXECUTED' and requires an approving operator
--- independent verification ---
outcome    : recovered | every observable breaching metric is back within tolerance
   [PASS] payment-service/latency_ms is back within tolerance  observed=10.0  expected=<= 118.8
incident status    : RESOLVED | remediation_state: VERIFIED_RECOVERED
```

**Lessons recorded**
- **The executor must not need host privileges.** The first version called
  `docker restart`, which means the API container needs the Docker socket -
  and the Docker socket is effectively root on the host. Handing it to the
  API would mean a compromise of the API is a compromise of the machine.
  The fixtures now expose `POST /admin/restart`, the service exits, and
  the runtime's restart policy brings it back. The executor's privilege is
  an ordinary HTTP call.
- **A component with no metrics endpoint is not a failing component.** The
  verifier first demanded reachability from *every* affected component,
  including a datastore that exposes no HTTP metrics, and reported
  "indeterminate" for a service that was demonstrably healthy. Components
  that cannot be observed are now excluded from the decision and reported
  as excluded - explicitly, rather than silently.
- **A rollback with no deployment history must be refused, not degraded.**
  The local sandbox has no deployment controller, so the executor refuses a
  rollback and says why. It reports the effect it actually performed
  rather than the one that was asked for.

**Still open**
- The rollback action is refused in this environment because the runtime
  cannot change the deployed image. It becomes live with a deployment
  controller, and the refusal is the correct behaviour until then.
- The workflow records the approval state and returns; it does not yet
  *suspend* on the approval and resume when the operator acts. The action
  is executed through the API rather than by the workflow resuming.

## Phase 7 — Fault catalogue and evaluation (DONE)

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


**Delivered**
- **The fault catalogue** (`chaos/catalog/nexus.yaml`): 17 scenarios across
  every layer the user asked for - edge, application, database, cache,
  queue, infrastructure, network, and a compound scenario that breaks two
  things at once. Each scenario declares its injection, its revert, its
  ground truth and its machine-checkable assertions.
- **The injector and the runner** (`nexus/faults.py`). The injector
  supports `app_fault`, `container`, `http_request` and `multi` kinds. The
  runner injects, waits for the system to notice, checks the assertions
  against what actually happened, and reverts in a `finally` so a failing
  assertion never leaves the system broken.
- **`nexus chaos catalog`**, **`inject`**, **`revert`**, **`test`**. The
  operator can inject a fault, watch the daemon detect it, and inspect the
  diagnosis.
- **`nexus benchmark reliability`** reports the duplicate incident rate, the
  lost-job count, the recovery success rate, MTTD and MTTR, and the queue
  lag.
- **`nexus benchmark load`** runs the same workload against 1, 2 and 4
  workers and reports throughput and latency at each, including the case
  where more workers do not help.

**Lessons recorded**
- **A scenario that cannot be undone contaminates every scenario after it.**
  The revert is declared, and the runner asserts the system returned to
  baseline between runs.
- **Ground truth is separate from the evidence.** The `ground_truth` block
  is used only to score the result. It is never visible to the diagnosis
  path - the same separation the claims audit insisted on for the
  benchmark datasets.
- **The `not_root_cause` field is the important one.** It encodes the
  distinction between the symptom and the cause: a 502 at the edge is a
  symptom, and the exhausted pool behind it is the cause.

**Still open**
- The request-triggered-failure scenario carries trigger ground truth, but
  the attribution accuracy is not yet measured end to end. That needs a
  request generator that propagates trace context and a verifier that
  checks the trace id against the ground truth.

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
