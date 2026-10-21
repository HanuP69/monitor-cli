# NEXUS: Autonomous Incident Intelligence & SRE Triage CLI

> ## ⚠️ Status: pre-refactor baseline
>
> This README describes the **inherited baseline**, frozen at commit `2f4e871`
> and captured by the test suite in `tests/`. NEXUS is being rebuilt around
> three pillars: reliable distributed execution, calibrated mathematical
> diagnosis, and evidence-grounded investigation.
>
> **Several claims in the original README were false and have been removed
> rather than restated.** The full audit is in
> [`docs/claims-audit.md`](docs/claims-audit.md), and it is executable — see
> [`tests/test_datasets.py`](tests/test_datasets.py) and
> [`tests/test_known_defects.py`](tests/test_known_defects.py).
>
> | Original claim | Reality |
> | --- | --- |
> | "OVERALL ACCURACY: 100.0%" | **Removed.** The label is encoded in the metric names. A memorising 1-NN trained on half the data scores **50/50 on the held-out half** of two of the three benchmark files. |
> | "GAIA" / "RCAEval" benchmark suites | **Removed.** Those JSON files are synthetic lookalikes, not the published benchmarks. The genuine RCAEval data is reachable and is labelled `EXTERNAL`. |
> | "MEAN TIME TO DIAGNOSE: 21 ms" | **Removed.** It measured a loopback HTTP round trip, not diagnosis. |
> | "100-scenario automated chaos benchmark" | **Removed.** No fault injection existed. `nexus inject` was documented but never registered. |
> | "Ingests telemetry via Redpanda (Kafka)" | **Removed.** Kafka was write-only — nothing consumed it. |
> | "If the vector database has an outage, the system still diagnoses" | **Removed.** `agent-engine/rag.py` opens a Qdrant client in `__init__`, so the app could not start without it. |
>
> **Current build:** [`docs/plan.md`](docs/plan.md) ·
> **Decisions:** [`docs/adr/`](docs/adr/) ·
> **CLI contract:** [`docs/cli-contract.md`](docs/cli-contract.md)

NEXUS is an autonomous Site Reliability Engineering (SRE) incident intelligence and root-cause analysis platform. It ingests high-frequency telemetry across distributed microservices via Redpanda (Kafka), correlates statistical anomalies using multi-agent state machines (LangGraph), grounds diagnostics in historical runbooks using vector retrieval (Qdrant), and calculates root-cause probabilities via Bayesian evidence fusion.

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
> The principle is preserved in the rebuild and is now enforced by a test:
> `tests/test_known_defects.py::test_defect_agent_engine_requires_qdrant_to_import`
> documents the defect, and the Phase 1 fix inverts it.

---

## Polyglot System Topology

```
+--------------------------------------------------------------------------+
|                           OPERATOR CLIENTS                               |
|                                                                          |
|   nexus auth login / register       nexus status                         |
|   nexus incidents                   nexus triage <id>                    |
|   nexus inject <scenario>           nexus evaluate --count 100           |
+------------------------------------+-------------------------------------+
                                     |
                                     | HTTP + Session Token
                                     v
+--------------------------------------------------------------------------+
|                    NODE.JS GATEWAY & SESSION DAEMON                      |
|                                                                          |
|   - Authentication: Salt + Scrypt hashing (MongoDB)                      |
|   - Stateful Sessions: Redis (Sliding 24h TTL, instant revocation)       |
|   - Service Registry & Incident State Machine                            |
+-------------------+----------------------------------+-------------------+
                    |                                  |
                    v                                  v
             +--------------+                   +--------------+
             |   MongoDB    |                   |    Redis     |
             |   Durable    |                   | Session Store|
             |   Storage    |                   | Locks/Dedupe |
             +--------------+                   +--------------+
                    ^                                  ^
                    |                                  |
        +===========+==================================+===========+
        |                    REDPANDA (KAFKA)                      |
        |        Topics: metric-events / system-events             |
        +===========================+==============================+
                                    |
                                    | Telemetry Stream
                                    v
+--------------------------------------------------------------------------+
|                 PYTHON AGENT ENGINE (FastAPI + LangGraph)                |
|                                                                          |
|   - Observation Layer: Z-Score (variance-floor), EWMA, Isolation Forest  |
|   - Multi-Agent Graph: Metric, Log, Dependency, and RAG Agents           |
|   - Vector Knowledge Base: Qdrant (Runbooks & Postmortems)               |
|   - Inference Engine: Grouped Bayesian Posterior Probability Updates     |
|   - Decision Policy: Confidence > 0.80 -> Automated Mitigation           |
+--------------------------------------------------------------------------+
```

---

## Quickstart

### 1. Start Infrastructure
```bash
docker compose up -d
```
Spins up:
- MongoDB (:27017)
- Redis (:6379)
- Redpanda Kafka (:9092)
- Qdrant Vector DB (:6333)

### 2. Start Gateway
```bash
cd backend/gateway
npm install
node index.js
```

### 3. Start Microservices & Traffic Generator
```bash
cd backend/services
npm install
node payment.js &
node inventory.js &
node order.js &
```

> `node simulator.js &` was listed in the original quickstart but that file
> was never committed. Use `nexus stress` (below) to generate load instead.

### 4. Start Python Agent Engine
```bash
cd agent-engine
python -m venv venv
.\venv\Scripts\pip install -r requirements.txt
.\venv\Scripts\python main.py
```

### 5. Run the CLI
```bash
cd cli
npm install

# Authenticate operator
node bin/nexus.js auth register admin@nexus.io admin123 "Lead SRE" --role ADMIN

# Check cluster topology mesh
node bin/nexus.js status

# Triage active incident
node bin/nexus.js triage INC-1001

# Run the evaluation benchmark
node bin/nexus.js evaluate --count 100
```

> `node bin/nexus.js inject REDIS_OVERLOAD` was listed in the original
> quickstart but was never registered in `cli/bin/nexus.js`. No fault
> injection exists in this baseline. The replacement is
> `nexus chaos inject <scenario-id>`, backed by a declarative catalogue with
> machine-checkable ground truth — see
> [ADR 0009](docs/adr/0009-fault-catalogue.md).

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
pip install pytest
python -m pytest              # 83 tests, ~1 second, no infrastructure required
python -m pytest -v           # verbose
```

The suite needs **no Docker, no Redis, no PostgreSQL and no Qdrant**. That is
deliberate: the diagnosis engine must be evaluable in isolation, which is
what makes a calibration study possible.

| File | What it locks down |
| --- | --- |
| `tests/test_math_engine_characterization.py` | The observable behaviour of the baseline engine — the acceptance criterion for the Phase 5 rewrite |
| `tests/test_known_defects.py` | Every known defect, asserted in executable form. When a defect is fixed, its test is **inverted in the same commit**, so the diff shows the behaviour changing from wrong to right |
| `tests/test_datasets.py` | Dataset schema, and the label-leakage proof |
| `tests/test_cli_surface.py` | The CLI command surface — the acceptance criterion for the Node → Typer port |
| `tests/test_repo_inventory.py` | Dependency map, compose inventory, and documentation consistency |

A failing `pytest` run blocks a commit.
