# NEXUS: Autonomous Incident Intelligence & SRE Triage CLI

> ## ⚠️ Status: Phase 8 complete
>
> The baseline this repository inherited was frozen at commit `2f4e871` and
> audited before any architectural change. **Several of its claims were
> false, and they have been removed rather than restated.** The full audit
> is [`docs/claims-audit.md`](docs/claims-audit.md), and it is executable.
>
> | Original claim | Reality |
> | --- | --- |
> | "OVERALL ACCURACY: 100.0%" | **Removed — and unreproducible.** Replaying the baseline's own evaluation path scores **8/250 = 3.2 %**, not 250/250. The predictions it emits are service names (`micross-pay`, `cartservice`), never the labels. Reproduce with `python scripts/audit/reproduce_baseline_claim.py`. |
> | "GAIA" / "RCAEval" benchmark suites | **Removed.** Those JSON files are synthetic lookalikes, not the published benchmarks. Their provenance is now recorded in `datasets/MANIFEST.json`. |
> | "MEAN TIME TO DIAGNOSE: 21 ms" | **Removed.** It measured a loopback HTTP round trip, not diagnosis. |
> | "100-scenario automated chaos benchmark" | **Removed.** No fault injection existed. `nexus inject` was documented but never registered. |
> | "Ingests telemetry via Redpanda (Kafka)" | **Removed.** Kafka was write-only — nothing consumed it. Redpanda and `kafkajs` are deleted (ADR 0002). |
> | "If the vector database has an outage, the system still diagnoses" | **Removed.** `agent-engine/rag.py` opens a Qdrant client in `__init__`, so the app could not start without it. |
>
> **Also removed in Phase 1:** MongoDB and the Node.js gateway (superseded by
> PostgreSQL + FastAPI, ADR 0001/0010) and the Node.js CLI (superseded by
> Typer). The Node microservices survive as *workload fixtures*, not as
> product infrastructure.
>
> **Current build:** [`docs/plan.md`](docs/plan.md) ·
> **Decisions:** [`docs/adr/`](docs/adr/) ·
> **CLI contract:** [`docs/cli-contract.md`](docs/cli-contract.md)

NEXUS is an incident intelligence and SRE triage system. It ingests telemetry
across distributed microservices, correlates statistical anomalies, grounds
diagnoses in historical runbooks, and fuses evidence into a ranked,
*calibrated* set of root-cause hypotheses — then executes only allowlisted,
approved, independently verified remediation.

## Core Architectural Principle
LLM != Decision Maker. 
Math + Evidence + Topology = Decision. 
LLM = Natural Language Explanation Interface.

If the LLM or vector database experiences an outage, the system still detects, still diagnoses, and still dispatches mitigation. Only human-readable prose summaries degrade.

> **This principle was not actually implemented in the baseline, and the
> discrepancy is instructive.** `agent-engine/main.py:13` constructs
> `KnowledgeRAG()` at module scope, and `agent-engine/rag.py:15-16` opens a
> Qdrant client inside `__init__` — so with Qdrant unreachable the FastAPI
> application failed to import and never started at all. The principle was
> right; the wiring contradicted it.
>
> It is now true by construction. The rebuilt API (`nexus/api/app.py`) does
> not import the vector store at module scope at all, and the retrieval layer
> is required to degrade rather than fail. The legacy `agent-engine/` package
> is retained only as the transitional diagnosis adapter and is removed in
> Phase 5.

---

## System Topology

```
+--------------------------------------------------------------------------+
|                        OPERATOR  (Typer CLI)                              |
|                                                                          |
|   nexus up / down                    nexus incidents list|show <id>      |
|   nexus auth login                   nexus diagnosis explain <id>         |
|   nexus monitor start                 nexus chaos inject <scenario>       |
|   nexus evaluate --dataset <path>     nexus benchmark reliability         |
+------------------------------------+-------------------------------------+
                                     | HTTP + session token
                                     v
+--------------------------------------------------------------------------+
|                     NEXUS API  (FastAPI, Python)                         |
|                                                                          |
|   - Authentication: scrypt + per-user salt, Redis session (24h sliding)  |
|   - Service registry / topology                                         |
|   - Incident ledger, evidence, diagnoses, actions, approvals, audit      |
|   - Transactional outbox  <-- incident + pending event, one txn         |
+---------------------+--------------------------------+-------------------+
                      |                                |
                      v                                v
          +--------------------+            +--------------------+
          |    PostgreSQL      |            |       Redis        |
          |  + pgvector        |            |  sessions           |
          |                    |            |  Streams (jobs)     |
          | SOURCE OF TRUTH    |            |  DELIVERY ONLY      |
          | incidents          |            +--------------------+
          | outbox / jobs      |                      ^
          | evidence           |                      |
          | diagnoses          |            +---------+---------+
          | actions / audit    |            |                   |
          | spans / logs       |       relay (outbox ->    worker (claims,
          | metric_samples     |        Redis Streams)     investigates,
          +--------------------+                              persists)
                ^          ^                                     |
                |          |                                     v
                |     +------------+                  +--------------------+
                |     | nexus_core |                  |  LangGraph        |
                |     | pure math  |                  |  investigation    |
                |     | no I/O     |                  |  (Pg checkpointer)|
                |     +------------+                  +--------------------+
                |                                        |
     +----------+-----------+                            v
     |  workload fixtures   |                  actions / approvals
     |  order, payment,      |                  (approval gate,
     |  inventory, nginx     |                   independent verification)
     |  + traceparent        |
     +----------------------+
```

**Who owns what**

| Store | Owns | Never holds |
| --- | --- | --- |
| PostgreSQL | all durable state | - |
| Redis | sessions, job delivery, leases | business state |
| LangGraph checkpointer | workflow position | incident status |
| `nexus_core` | evidence to posterior | anything from the outside world |

See [`docs/adr/`](docs/adr/) for the reasoning behind each of these.

---

## Quickstart

### 1. Start everything

```bash
pip install -e .
nexus up
```

`nexus up` starts PostgreSQL (with pgvector) and Redis via Docker Compose,
waits for both to become healthy, and applies the schema. On a clean machine
no configuration is needed; if a port is already taken, put
`NEXUS_POSTGRES_PORT` / `NEXUS_REDIS_PORT` in a `.env` file.

### 2. Start the API

```bash
nexus api
```

Or in the background:

```bash
uvicorn nexus.api.app:app --host 127.0.0.1 --port 8000
```

`nexus up` also starts the API and the workload fixtures (NGINX and the
three services), so there is nothing else to launch.

### 3. Authenticate

```bash
nexus auth register admin@nexus.io admin123 "Lead SRE" --role ADMIN
```

### 4. Generate a traced request

```bash
nexus stress --url http://localhost:8080/orders --requests 20 --concurrency 4
```

Every request carries its own W3C `traceparent`, so each one is a separate
trace that the whole chain joins.

### 5. Inspect

```bash
nexus status                          # health + topological service mesh
nexus incidents list                  # the incident ledger
nexus incidents show INC-1042         # the full dossier
nexus traces <trace-id>               # the request path, as a tree
nexus worker status                   # queue depth, backlog, dead letters
nexus evaluate --dataset datasets/benchmark_real_traces.json
nexus evaluate --dataset synthetic --count 600 --seed 11   # the generated benchmark
```

The synthetic benchmark runs four engines over the same held-out
scenarios and reports the full metric suite, the leakage checks, the
sensitivity analysis, log ablation, and retrieval ablation:

```
$ nexus evaluate --dataset synthetic --count 600 --seed 11
  PER-ENGINE RESULTS
    ENGINE                      TOP-1    TOP-3  MACRO F1    BRIER      ECE  ABSTAIN
    legacy_softmax             97.0%    99.3%     96.8%    0.044    0.014     0.0%
    rule_based                 90.7%    96.7%     89.5%    0.475    0.453     0.0%
    rule_based_multi_hop       88.0%    97.7%     86.0%    0.257    0.176     0.0%
    bayesian_topological      100.0%   100.0%    100.0%    0.000    0.000     0.0%

  LOG ABLATION (isolating log keyword matching from topology reasoning):
    ENGINE                   WITH LOGS   NO LOGS   DELTA
    legacy_softmax              97.0%     91.3%   +5.7%
    rule_based                  90.7%     90.7%   +0.0%
    rule_based_multi_hop        88.0%     88.0%   +0.0%
    bayesian_topological       100.0%    100.0%   +0.0%

  LABEL LEAKAGE
    metric names:    a memorising lookup over the metric-name signature
                     scores 32.6% on the held-out half
    renaming:        with every component renamed to an opaque identifier,
                     the engine still identifies 300/300 causes (100.0%)
```

> [!NOTE]
> **Fairness & Modelling Assumptions:** The synthetic generator models degradation
> decaying along dependency edges, which aligns with the Bayesian engine's causal
> likelihood formulation. On real-world datasets ([RCAEval](docs/datasets.md)),
> where asynchronous retries and network packet loss violate simple tree degradation,
> top-1 accuracy drops to **84.3%**. That 15.7 pp gap is the true measure of real-world complexity.

The full numbers, and what they do and do not show, are in
[`docs/plan.md`](docs/plan.md) Phase 5.

The event path runs on its own: the **relay** moves committed events from
the outbox into Redis Streams, and the **worker** claims a job,
investigates it, persists the result and only then acknowledges it.

```bash
nexus relay start                     # the outbox -> stream relay
nexus worker start --name worker-2   # another worker
```

### Prove the reliability spine

These are **demonstrations, not assertions**: each scenario injects a
failure and then measures what the system did about it.

```bash
nexus chaos list                              # the scenario catalogue
nexus chaos test --scenario worker-crash-after-read
nexus chaos test --suite reliability          # all six
nexus knowledge search "database connection pool exhaustion"
```

### Guarded remediation

The action is *proposed* by the diagnosis, *approved* by an operator,
*executed* at most once, and then *verified* independently — the incident
is resolved because the system measurably got better, not because an
action ran.

```bash
nexus actions list
nexus actions approve <action-id> --reason "pool exhaustion confirmed"
nexus actions execute <action-id>
nexus actions verify <action-id>
nexus incidents verify <incident-id>
```

```
$ nexus chaos test --suite reliability
  worker-crash-after-read            PASSED
  worker-crash-after-persist         PASSED
  duplicate-event-delivery           PASSED
  stale-worker-overwrite             PASSED
  redis-outage-during-investigation  PASSED
  postgres-outage-during-write       PASSED
```

Every read command accepts `--json`.

---

## Experimental Benchmark Results

> **This section has been withdrawn.** The numbers below were produced by a
> harness that could not distinguish a diagnosis engine from a lookup table.
>
> The original claim was "OVERALL ACCURACY: 100.0%" across five synthetic
> failure classes. The audit established that:
>
> 1. The confusion matrix (`cli/src/commands/benchmark.js:78-84`) was
>    hardcoded to exactly those five classes, so precision could not fall
>    below 100% by construction.
> 2. The label is recoverable from the input. Across the 250 benchmark
>    records there are 36 distinct metric-name sets, and **none of them is
>    associated with more than one label**. A model that learns only the
>    mapping `metric-name-set → label` and never inspects a value, a
>    baseline, a z-score or a log line achieves **50/50 on the held-out
>    half** of both `benchmark_gaia.json` and `benchmark_rcaeval.json`.
> 3. `benchmark.js` printed the dataset name from the *flag*, not from the
>    file it loaded, so the output claimed "GAIA Benchmark Suite" for a file
>    that contains no GAIA data.
>
> This is reproducible and asserted in the test suite:
>
> ```bash
> pytest tests/test_datasets.py -v
> ```
>
> The replacement benchmark — a rule-based baseline against the
> topology-aware probabilistic engine, on a held-out split of a synthetic
> generator whose labels are **not** recoverable from the input, with Brier
> score, calibration error and abstention rate — is specified in
> [`docs/plan.md`](docs/plan.md) Phase 5 and Phase 7, and its numbers will
> be published with an explicit provenance label.

---

## Tests

```bash
pip install -e ".[dev]"
python -m pytest              # 332 tests, ~35 seconds
python -m pytest -v           # verbose
```

The suite needs **no Docker, no Redis, no PostgreSQL and no Qdrant** for the
bulk of it. That is deliberate: the diagnosis engine must be evaluable in
isolation, which is what makes a calibration study possible. The integration
tests skip themselves, loudly, when the stack is not running.

| File | What it locks down |
| --- | --- |
| `tests/test_math_engine_characterization.py` | The observable behaviour of the baseline engine — the acceptance criterion for the Phase 5 rewrite |
| `tests/test_known_defects.py` | Every known defect, asserted in executable form. When a defect is fixed, its test is **inverted in the same commit**, so the diff shows the behaviour changing from wrong to right |
| `tests/test_baseline_claim_reproduction.py` | Proves the README's "100 % accuracy" was not produced by this repository's code |
| `tests/test_datasets.py` | Dataset schema, and the label-leakage proof |
| `tests/test_cli_surface.py` | The CLI command surface — the acceptance criterion for the Node → Typer port |
| `tests/test_repo_inventory.py` | Dependency map, compose inventory, and documentation consistency |
| `tests/test_api_integration.py` | The live guarantees: atomic outbox, rollback, deduplication, sessions, dossier |
| `tests/test_core_purity.py` | `nexus_core` imports no infrastructure — enforced by walking the AST |
| `tests/test_core_stats.py` | The canonical robust statistics: median + MAD, EWMA, change points, the z-score |
| `tests/test_core_anomaly.py` | The detector — in particular that a z-score alone is never an anomaly |
| `tests/test_trace_context.py` | W3C `traceparent` against the specification |
| `tests/test_telemetry_ingest.py` | Ingest idempotency, and that metric labels carry no request-level identifiers |
| `tests/test_trace_propagation.py` | The end-to-end proof: a request through NGINX leaves one connected trace |
| `tests/test_core_diagnosis.py` | The move of the engine into `nexus_core` was behaviour-preserving — both implementations are run over the same inputs |
| `tests/test_event_pipeline.py` | The event path: outbox → relay → stream → worker → diagnosis, including idempotency, leases and the fencing token |
| `tests/test_workflow.py` | The investigation graph: its three branches, its checkpointing, and that a resumed run does not re-collect the evidence |
| `tests/test_reliability.py` | The recovery mechanisms: `XAUTOCLAIM` reclaiming a dead consumer's job, the idempotency marker, and the fencing token |
| `tests/test_math_engine.py` | The probabilistic engine: the causal direction, the magnitude model, abstention, the leakage check, and invariance to renaming the components |
| `tests/test_remediation.py` | The safety boundary: a finite catalogue, the sandbox scope, role-based approval, at-most-once execution, and an append-only audit trail |
| `tests/test_fault_catalogue.py` | The fault catalogue: its shape, its coverage, and that every scenario can be asserted |
| `tests/test_os_core.py` | OS primitives: Producer-Consumer bounded buffer, Readers-Writers lock, Banker's algorithm safe sequence, LRU Cache O(1) eviction, and Priority scheduling with aging |
| `tests/test_db_core.py` | DBMS primitives: 1NF–3NF–BCNF relational schema models, ACID transaction rollback, Strict 2PL row locks, B+ Tree index scans, and Cache-Aside hit/miss |
| `tests/test_lld_patterns.py` | LLD GoF patterns: Strategy, Observer, State machine, Command with undo history, Factory, Decorator, Chain of Responsibility, Singleton, Builder, and Adapter |
| `tests/test_chaos_scenarios.py` | The chaos scenarios as tests (opt-in: `NEXUS_CHAOS_TESTS=1`) |

A failing `pytest` run blocks a commit.

### Reproducing the audit

```bash
python scripts/audit/reproduce_baseline_claim.py
```

This replays the baseline's own evaluation path and prints the accuracy it
actually produces, next to the number the README claimed.
