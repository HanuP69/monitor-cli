# NEXUS incident triage and root-cause analysis

NEXUS collects service telemetry and ranks likely root causes using a Bayesian
model and the service dependency graph. PostgreSQL holds the incident ledger,
the transactional outbox and LangGraph checkpoints. Redis Streams delivers jobs.

## Decision boundary

The Bayesian engine owns the ranking, confidence and abstention. A close call
gets a wider telemetry window for operator review. Failed diagnoses and missing
runbooks stop before any action proposal. The action catalogue, approval checks
and sandbox policy enforce what an operator can execute.

The worker always records a factual explanation. To append an optional model
summary, install the matching Python SDK in the worker environment and set
`NEXUS_LLM_PROVIDER` to `openai`, `anthropic` or `ollama`. Only the selected
cause, confidence and margin enter the prompt. Text is added after the proposal
step and cannot change the decision. Leaving the variable unset disables model
calls. The old judge and fusion settings have no effect.

See the [architecture decisions](docs/adr/), [claims audit](docs/claims-audit.md)
and [benchmark report](docs/benchmark-report.md).

## System Topology

```
+--------------------------------------------------------------------------+
|                        OPERATOR  (Typer CLI)                              |
|                                                                          |
|   nexus up / down                    nexus incidents list|show <id>      |
|   nexus auth login                   nexus incidents triage <id>          |
|   nexus monitor start                 nexus chaos test --scenario ID       |
|   nexus evaluate --dataset <path>     nexus chaos test --suite reliability |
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
          |  full-text search  |            |  sessions           |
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

`nexus up` starts the stack via Docker Compose, applies migrations, seeds
the service registry and indexes the local runbooks. The included PostgreSQL
image supports older volumes with pgvector. New schemas use native full-text
search and require no vector extension.

### 2. Authenticate

```bash
nexus auth register admin@nexus.io admin123 "Lead SRE" --role ADMIN
```

### 3. Generate a traced request

```bash
nexus stress --url http://localhost:8080/orders --requests 20 --concurrency 4
```

Every request carries its own W3C `traceparent`, so each one is a separate
trace that the whole chain joins.

### 4. Inspect

```bash
nexus status                          # health + topological service mesh
nexus incidents list                  # the incident ledger
nexus incidents show INC-1042         # the full dossier
nexus traces <trace-id>               # the request path, as a tree
nexus worker status                   # queue depth, backlog, dead letters
nexus evaluate --dataset datasets/benchmark_real_traces.json
nexus evaluate --dataset synthetic --count 600 --seed 11   # the generated benchmark
```

The synthetic benchmark compares four engines, checks for label leakage,
renames components and measures calibration. Its generator shares assumptions
with the Bayesian engine. Use the separate RCAEval adapter for external data.

```bash
pip install -e ".[rcaeval]"
nexus evaluate --dataset rcaeval --json
```

On a cached RE2-OB run, 83 of 90 cases had usable evidence. The engine
identified the cause first in 71 cases (85.5%) and in the top three in 74
(89.2%). See [dataset details and exclusions](docs/datasets.md).

The event path runs on its own: the **relay** moves committed events from
the outbox into Redis Streams, and the **worker** claims a job,
investigates it, persists the result and only then acknowledges it.

```bash
nexus relay start                     # the outbox -> stream relay
nexus worker start --name worker-2   # another worker
```

### Test recovery in a disposable local stack

The six scenarios stop services or interrupt workers. Use an idle sandbox.
Worker crash and duplicate delivery tests refuse to clear an existing backlog.
Add `--json` for machine-readable checks. A failed check returns exit code 1.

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

For a guided local demo, run `.\demo.ps1` or `bash demo.sh`. The demo
preserves volumes, generates traffic and follows the incident from the
worker crash through diagnosis. Review each proposed sandbox action.
Press Enter to skip execution. The final step compares four engines on
synthetic data.

---

## Inherited benchmark claim

**This section has been withdrawn** from the original results. The old
100% claim reproduced at **8/250 (3.2%)**. Its JSON fixtures have recoverable
labels and are separate from RCAEval. The four Python files in `agent-engine/`
are frozen inputs for the audit and parity tests. The worker uses `nexus_core`.

## Tests

```bash
pip install -e ".[dev,agent,rcaeval]"
python -m pytest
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
| `tests/test_chaos_cli.py` | Scenario selection, structured output, backlog protection and recovery checks |
| `tests/test_chaos_scenarios.py` | The chaos scenarios as tests (opt-in: `NEXUS_CHAOS_TESTS=1`) |

### Reproducing the audit

```bash
python scripts/audit/reproduce_baseline_claim.py
```

The audit exits with status 1 when the baseline fails to reproduce the original claim.
