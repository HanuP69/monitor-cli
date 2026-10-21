# NEXUS Claim Audit

**Status:** Phase 0 · Baseline (`2f4e871`) · Pre-refactor
**Purpose:** Every quantitative or qualitative claim made by this repository is
labelled with its provenance. Claims that cannot be substantiated are marked
**UNVERIFIED** and are not allowed to appear in the README, the CLI output, or
the final benchmark report until they are either measured or removed.

## Provenance labels

| Label | Meaning |
| --- | --- |
| `MEASURED` | Produced by a reproducible script in this repo against a named dataset. Command included. |
| `SYNTHETIC` | Produced against data this repo generated itself. Ground truth is known by construction. **Not evidence of real-world accuracy.** |
| `EXTERNAL` | Produced against a third-party published dataset, fetched at runtime. Provenance and licence recorded. |
| `UNVERIFIED` | Asserted somewhere in the repo but not reproducible, or demonstrably false. **Must not be published.** |

---

## 1. The two claims that must be corrected immediately

These appear in `README.md` and in the CLI's own output. They are the first
thing an interviewer will read, and both are indefensible.

### 1.1 `README.md:131` — "OVERALL ACCURACY: 100.0%"

**Verdict: `UNVERIFIED` → **UNREPRODUCIBLE**. The number cannot have been produced by the code in this repository. Must not be published.**

This is stronger than "the metric is leaky". It was tested directly.

#### The reproduction

`scripts/audit/reproduce_baseline_claim.py` replays the baseline's own
evaluation path exactly:

1. `cli/src/commands/benchmark.js:99-107` POSTs to `/triage` with
   `{incident_id, service, symptoms, logs}` — and **without** `nodes`,
   `edges` or `topology`.
2. `agent-engine/main.py:47-56` therefore builds `active_topology = {}`.
3. `agent-engine/graph.py` runs the LangGraph graph, whose Supervisor calls
   `infer_root_cause_topological`.

Running that path over the three benchmark files gives:

| Dataset | Baseline pipeline top-1 | Records producing **zero** metric evidence |
| --- | --- | --- |
| `benchmark_gaia.json` | **0 / 100 = 0.0 %** | 17 / 100 |
| `benchmark_rcaeval.json` | **0 / 100 = 0.0 %** | 19 / 100 |
| `benchmark_real_traces.json` | **8 / 50 = 16.0 %** | 13 / 50 |
| **Total** | **8 / 250 = 3.2 %** | 49 / 250 |
| *README claims* | *250 / 250 = 100.0 %* | — |

The predictions the baseline engine actually emits are **service names** —
`micross-pay`, `cartservice`, `paymentservice`, `frontend` — and never the
labels `redis`, `mongodb`, `payment-service`, `traffic`, `memory_leak`.

#### Why it cannot score higher

1. **The candidate set is the anomaly target, and the symptoms carry no
   `service` field.** `infer_root_cause_topological` resolves the target as
   `a.get("service") or a.get("target") or a.get("node") or service`
   (`math_engine.py:89`). The dataset symptoms have none of the first
   three, so the target is always the incident's *service name*. Three of
   the five label classes (`mongodb`, `traffic`, `memory_leak`) are
   therefore **structurally unreachable** — 152 of 250 records have a label
   the engine cannot emit under any circumstances.
2. **No topology is sent.** `get_downstream_descendants` always returns
   `[]`, so the topological reasoning — the one genuinely interesting idea
   in the engine — never executes in the benchmark at all.
3. **`MetricAgent` cannot see the dataset's z-scores.** It recomputes them
   against an in-process history that starts empty
   (`agents.py:11,21-22`), so z is `0.0` for every metric on the first
   observation. Only the hardcoded thresholds can produce evidence, and
   `error_rate` is misclassified as `TRAFFIC` (`math_engine.py:29-34`, the
   keyword-ordering bug), so it produces none. 49 of 250 records yield no
   metric evidence whatsoever.
4. **The confusion matrix was hardcoded** to exactly the five label classes
   (`benchmark.js:78-84`), so a prediction outside the set was never
   counted as a false positive.

#### The label also leaks

Independently of the above, the label is recoverable from the input alone.
Across the 250 records there are only 36 distinct metric-name sets, and
**none is associated with more than one label**. A model that learns only
`metric-name-set → label` and never inspects a value, a baseline, a
z-score or a log line scores **50 / 50 on the held-out half** of both
`benchmark_gaia.json` and `benchmark_rcaeval.json`. See
`tests/test_datasets.py::test_memorising_1nn_achieves_perfect_accuracy_on_a_heldout_split`.

#### Enforcement

- `tests/test_baseline_claim_reproduction.py` asserts the baseline pipeline
  scores below 20 % and that it predicts service names rather than labels.
  It is inverted in Phase 6.
- `nexus evaluate` now runs a **leakage detector** before reporting any
  accuracy (`nexus/evaluate.py::detect_label_leakage`) and prints a warning
  when the label is recoverable from the features.

**Replacement claim (to be produced in Phase 6):** accuracy of the
topology-aware probabilistic engine on a held-out split of the synthetic
generator, reported against a rule-based baseline, with a Wilson confidence
interval and an explicit statement that the data is synthetic.

### 1.2 `README.md:135` / CLI output — "MEAN TIME TO DIAGNOSE: 21 ms"

**Verdict: `UNVERIFIED` — measures the wrong thing. Must not be published.**

`benchmark.js:97` measures the wall time of an HTTP round trip to
`/triage` on `localhost`. `agent-engine/math_engine.py:50-142` performs no
I/O: it iterates a small dict of candidates and applies a softmax. The measured
value is dominated by loopback HTTP and the interpreter's warm-up, not by any
diagnosis work.

**Replacement claim:** end-to-end latency must be decomposed into
`ingest → enqueue → dequeue → investigate → persist`, measured from the
`detected_at` timestamp of the source event, on a stated hardware profile.

### 1.3 CLI output — "GAIA Benchmark Suite" / "RCAEval Benchmark Suite"

**Verdict: `UNVERIFIED` → actually `SYNTHETIC` lookalikes. Must not be published under these names.**

- `datasets/benchmark_gaia.json` is 100 hand-authored records with the same
  schema as the others. It is **not** the GAIA benchmark.
- `datasets/benchmark_rcaeval.json` is 100 hand-authored records with the same
  schema. It is **not** the RCAEval benchmark.
- The genuine RCAEval data *is* reachable: `agent-engine/download_dataset.py`
  pulls real `metrics.parquet` / `logs.parquet` from
  `huggingface.co/datasets/phamquiluan/RCAEval`. That path is `EXTERNAL` and
  must be labelled as such, including the licence.

`cli/src/commands/benchmark.js:34-36` prints the "GAIA" and "RCAEval" names
unconditionally, regardless of which file was actually loaded.

---

## 2. Claim-by-claim register

### 2.1 Architecture claims

| # | Claim | Location | Label | Finding |
| --- | --- | --- | --- | --- |
| A1 | "Ingests telemetry via Redpanda (Kafka)" | `README.md:3` | `UNVERIFIED` | **Kafka is write-only.** `backend/services/telemetry.js:30,56` publish to topics `metric-events` / `system-events`. `agent-engine/requirements.txt:9` lists `aiokafka`, which is imported nowhere. There is no consumer in the repository. The live data path is HTTP polling by `cli/src/commands/monitor.js:82`. |
| A2 | "Vector retrieval via Qdrant" | `README.md:3` | `MEASURED` (used) | `agent-engine/rag.py` genuinely uses Qdrant. But see A3. |
| A3 | "If the LLM or vector database experiences an outage, the system still detects, still diagnoses" | `README.md:10` | **`UNVERIFIED` — contradicted by the import graph** | `agent-engine/main.py:13` constructs `KnowledgeRAG()` at module import; `agent-engine/rag.py:15-16` opens a Qdrant client and loads a `SentenceTransformer` in `__init__`. If Qdrant is unreachable, the FastAPI application fails to import and the service does not start. Verified: `qdrant_client` is the only dependency in `agent-engine/requirements.txt` that is not installed in this environment. |
| A4 | "Redis … Session Store / Locks/Dedupe" | `README.md:40` | `MEASURED` (partially) | `backend/gateway/redis.js` implements sessions only. There is no locking or deduplication use of Redis anywhere. |
| A5 | "Multi-Agent Graph: Metric, Log, Dependency, and RAG Agents" | `README.md:55` | `MEASURED` | `agent-engine/graph.py` defines four nodes. However `LogAgent` (`agents.py:46-50`) and `DependencyAgent` (`agents.py:53-63`) perform no analysis: they copy input into an `evidence` list, and `DependencyAgent` hardcodes `impactScore: 0.85` for every edge. |
| A6 | "Grouped Bayesian Posterior Probability Updates" | `README.md:56` | **`UNVERIFIED` — there is no Bayes** | `agent-engine/math_engine.py:130-137` applies a softmax with a hardcoded `temperature = 1.2` to a hand-tuned score. There are no priors, no likelihoods, and no grouping. The output is a normalised score, not a posterior probability. |
| A7 | "Decision Policy: Confidence > 0.80 → Automated Mitigation" | `README.md:57` | `MEASURED` (mechanism) | `math_engine.py:162`. **The gate is uncalibrated.** A softmax over hand-weighted scores is systematically overconfident, so this threshold fires far more often than an 80 % posterior would. This is the most consequential defect in the repository: an unvalidated statistic is used as an authorisation criterion. |
| A8 | "MongoDB: Durable Storage" | `README.md:39` | `MEASURED` (written) | Mongo is written by the gateway. But the engine never writes to it — see R2. |

### 2.2 Reliability / durability claims

| # | Claim | Label | Finding |
| --- | --- | --- | --- |
| R1 | "Transactional outbox" / durable delivery | — | **Does not exist.** No outbox pattern anywhere. |
| R2 | The incident ledger is populated by live monitoring | `README.md:113` (workflow) | **False.** `backend/gateway/routes/incidents.js:137` defines `POST /:id/diagnosis`, but nothing calls it. `cli/src/api.js:61-66` only exposes `GET` for incidents — there is no create or update call in the CLI at all. `cli/src/commands/monitor.js:284` posts to `/triage`, prints the dossier to stdout and discards it. Live monitoring and the incident ledger are disconnected systems. |
| R3 | Idempotent processing | — | **Does not exist.** No event dedup key, no unique constraint on any event table (`models.js:112-121` declares `eventId` unique, but nothing writes to `Event`). |
| R4 | Worker recovery / redelivery | — | **Does not exist.** There is exactly one process, and it holds state in RAM (`agents.py:11`). |
| R5 | "Automatic recovery rate 84 %" | `README.md:133` | `UNVERIFIED` — this is the fraction of benchmark records whose *confidence* exceeded 0.80 (`benchmark.js:124`), not a recovery rate. No recovery is ever performed. |

### 2.3 Diagnosis-accuracy claims

| # | Claim | Location | Label | Finding |
| --- | --- | --- | --- | --- |
| D1 | "OVERALL ACCURACY: 100.0 %" | `README.md:131` | **`UNREPRODUCIBLE`** | See §1.1. The baseline pipeline scores 8/250 = 3.2 %, not 250/250. The number could not have been produced by the code in this repository. |
| D2 | Per-class precision/recall/F1 of 100 % across 5 classes | `README.md:138-142` | `UNVERIFIED` | Same cause as D1. Additionally the five classes are *not* mutually exclusive in the data: `payment-service` failures and `memory_leak` failures are both observed on `payment-service`, and the taxonomy mixes a *component* (`redis`), a *workload* (`traffic`) and a *defect* (`memory_leak`) at the same level. |
| D3 | "RCAEval … (100 Cases - Online Boutique / TrainTicket)" | `benchmark.js:34` | `UNVERIFIED` | The file loaded is a synthetic lookalike. See §1.3. |
| D4 | "GAIA … (100 Cases - CloudWise MicroSS)" | `benchmark.js:40` | `UNVERIFIED` | Same. |
| D5 | "Nexus Production Outages (50 Incident Traces)" | `benchmark.js:25,42` | `UNVERIFIED` | `datasets/benchmark_real_traces.json` contains no production data. Its records use the same synthetic template as the others, with `id` values such as `PROD-01` and `NOISY-14`. The `production-cluster-incident.json` and `production-rds-slow-query.json` files carry `"source": "OpenTelemetry OTLP Collector v0.96.0"` and `"source": "AWS CloudWatch Container Insights"` strings but no trace data, no span data and no raw metric series. |
| D6 | "100-scenario automated chaos benchmark" | `README.md:117-118` | **`UNVERIFIED` — the feature does not exist** | `nexus evaluate --count 100` reads a static JSON file. There is no chaos injection anywhere in the repository. `nexus inject` is documented at `README.md:115` but **is not registered** in `cli/bin/nexus.js` (which defines `auth`, `status`, `incidents`, `triage`, `stress`, `evaluate`, `replay`, `monitor` only). |
| D7 | "100-scenario automated chaos benchmark" — `simulator.js` | `README.md:86` | `UNVERIFIED` — **file absent** | `backend/services/simulator.js` does not exist. |

### 2.4 RAG claims

| # | Claim | Label | Finding |
| --- | --- | --- | --- |
| G1 | RAG grounds diagnostics in historical runbooks | `README.md:3` | `MEASURED` (mechanism) — `rag.py` indexes the `knowledge/` tree into Qdrant and `main.py:41-45` queries it. |
| G2 | RAG improves diagnosis | — | **Never measured.** No ablation exists — no run with RAG disabled. |
| G3 | Any notion of retrieval quality | — | **Not measurable at present.** The corpus is 10 documents totalling ~7.4 KB (4 runbooks + 4 postmortems + 1 topology file, each 0.5–0.9 KB). Recall@5 over a 10-document corpus is ≈1.0 by construction. A retrieval benchmark requires a materially larger corpus. |

### 2.5 Requests and remediation

| # | Claim | Label | Finding |
| --- | --- | --- | --- |
| P1 | "Autonomous" mitigation | `README.md:1` | `UNVERIFIED` — no mitigation is ever executed. `evaluate_decision_policy` (`math_engine.py:144-163`) returns a **string**, which the CLI prints. |
| P2 | Action strings are safe to run | `math_engine.py:154` | The engine emits `f"docker restart {container_name}"`. Nothing executes it today, which is the only reason this is not a vulnerability. It must be replaced by a typed action catalogue before any executor exists. |
| P3 | Evidence values are observed | `agents.py:39-40` | **`UNVERIFIED` — two fields are fabricated.** `"baseline": round(mean, 2) if mean > 0 else 10.0` invents a baseline of `10.0`; `"zScore": round(z, 2) if abs(z) > 0.1 else 8.5` reports a **z-score of 8.5** for a metric that was statistically unremarkable. The operator-visible evidence matrix is therefore not trustworthy. |

---

## 3. Publicly-measurable baseline (the numbers we are allowed to stand behind today)

These are the only claims in the repository that survive scrutiny as of the
baseline commit:

| Claim | Command | Source |
| --- | --- | --- |
| The repository contains zero automated tests. | `pytest` collects 0 items; no Jest dependency exists. | baseline `2f4e871` |
| The event pipeline is `SERVICE → Kafka → (nothing)`. | `grep -r "KafkaConsumer\|aiokafka" --include=*.py` → 1 hit, an unused `requirements.txt` line. | baseline `2f4e871` |
| `agent-engine` cannot start without Qdrant. | `import qdrant_client` → `ModuleNotFoundError`. | baseline `2f4e871` |
| Three divergent implementations of z-score exist. | `monitor.js:74` (floor 1.0), `math_engine.py:4` (floor 0.05·mean), `run_real_noisy_evaluation.py:76` (floor max(std, 0.08·mean, 0.5)). | baseline `2f4e871` |
| The `knowledge/` corpus contains 10 documents, ~7.4 KB total. | `wc -c knowledge/**/*.md` | baseline `2f4e871` |

---

## 4. What this audit obliges us to build

| Obligation | Owner phase |
| --- | --- |
| A synthetic incident generator with known ground truth, where the label is **not** recoverable from the input. | Phase 6 |
| A rule-based baseline engine, so the probabilistic engine has something to beat. | Phase 4 |
| Calibration metrics (Brier score, reliability diagram) and an abstention rate. | Phase 4 |
| Held-out split, with ground truth never visible to the diagnosis path. | Phase 6 |
| An ablation for RAG (with and without retrieval) and a corpus large enough for the metric to be meaningful. | Phase 6 |
| A decomposed latency measurement, not a loopback HTTP timer. | Phase 6 |
| `EXTERNAL` labelling and licence capture for anything fetched from RCAEval or elsewhere. | Phase 6 |

---

## 5. Enforcement

1. Any number in the README or CLI output must carry a provenance label, or
   be deleted.
2. The CLI must not print a dataset name that does not match the file it
   actually loaded. `benchmark.js:34-40` must be corrected to read the name
   from the file, not from the flag.
3. A failing `pytest` run blocks a commit. The suite includes
   `tests/test_known_defects.py`, whose assertions describe the *current*
   defective behaviour. When a defect is fixed, that test is inverted in the
   same commit — so the diff shows the behaviour changing from wrong to right.
