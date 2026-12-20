# NEXUS simplification report

## Second cleanup

The current checkout has **18,383 Python lines in 79 files**, down from
20,612 lines in 83 files at the start of this pass. That removes
**2,229 lines net (10.8%)**, including comments and blank lines. Across
both passes the reduction is 4,651 lines from the original 23,034.

| Area | Removed or consolidated | Retained |
| --- | --- | --- |
| Core | Unused metric buckets, row conversion, distribution fitting, prior and distribution overrides, temporal decay and joint attribution | Uniform priors, topology, direction, log severity, calibrated scoring and abstention |
| Runtime | Duplicate CLI handlers, repeated crash setup, action ID generation, YAML lookup methods and unused helpers | Six recovery scenarios, YAML topology onboarding, OpenTelemetry, outbox, checkpoint recovery and fencing |
| Evaluation | Load and reliability benchmark commands, standalone YAML fault injector, synthetic runbook generator and retrieval benchmark | RCAEval, all four comparison engines, leakage and renaming checks, log ablation and real runbook search |
| Operations | Duplicate demo flows and selection of the newest global action | All three explanation providers, policy, approvals, sandbox execution and independent verification |

### Changes visible to callers

- Use `nexus chaos list` and `nexus chaos test --suite reliability`
  on an idle sandbox. The CLI emits a JSON object for one scenario and an
  array for a suite. A failed check returns exit code 1. Crash and duplicate
  delivery rehearsals refuse a busy queue. Recovery acknowledges work only
  after successful processing.
- The core result no longer contains `jointRootCauses`. Synthetic evaluation
  no longer emits `rag`. The sensitivity test now increases metric z-scores
  by 0%, 20% and 40% with logs held fixed. The old code reassigned a local
  module variable without changing the engine.
- Runbook search excludes previously generated documents. Stored data
  and volumes were left intact. The shared demo follows its own recovery
  incident and asks before approving and executing a sandbox action.

### Verification

- All 83 scored RCAEval cases matched the saved results for all four engines.
  Top-1 stayed at 71/83 (85.5%) and Top-3 at 74/83 (89.2%). Brier stayed
  at 0.2198 and ECE at 0.0971. Seven of 90 cases had no usable evidence.
  The difference from the older 84.3% and 88.0% figures predates this pass.
- With seed 11 and count 600, each of decay, retry storm and packet loss
  scored 300 scenarios. All comparable report fields matched after excluding
  duration and the retired retrieval experiment. The baseline audit still
  reproduces 8/250 (3.2%).
- Pytest collected 352 tests across 23 files. 276 passed and 76 skipped.
  An isolated FastAPI run with temporary PostgreSQL and FakeRedis passed
  43 tests including 31 skipped in the regular run. **307 distinct tests
  passed** across the two runs.
- A separate simulation passed both worker crash points, duplicate delivery
  and stale-write rejection. It also verified indexing 13 documents twice,
  ignoring generated documents, checkpoint reopening and one action proposal.
  Container controls and crashes were simulated. No action was executed.
- Compose configuration and both demo scripts passed syntax checks. Docker
  Desktop was unavailable, so live container failures, real Redis recovery
  and the end-to-end demo remain unverified.

## First cleanup (historical)

The Bayesian engine now makes the entire ranking decision. The cleanup removed
**2,422 Python lines net**. All 83 scored RCAEval cases produced the same
predictions before and after the changes.

### What changed

| Area | Change | Practical effect |
| --- | --- | --- |
| [Investigation](../nexus/workflow.py) | Removed the model judge, critic, score fusion, shadow mode and fusion calibration. | The model can only append prose after a proposal. Even shadow mode previously allowed the critic to change routing. |
| [Escalation](../nexus/workflow.py) | Failed and abstaining diagnoses stop before proposal. A close call gets one wider telemetry window. | The operator receives extra context without rescoring the same symptoms or persisting duplicate rounds. |
| [Evidence](../nexus/investigation.py) | Replaced the provider wrappers and unused Prometheus and Loki adapters with direct PostgreSQL collection. | The standard API, registry, traces and metric collection remain. Custom Python imports of the removed adapters must change. |
| [Knowledge base](../nexus/knowledge.py) | Unified document loading, indexing and search. `nexus up` indexes the local corpus. | PostgreSQL full-text search handles runbooks. Fresh schemas no longer create unused embeddings or vector indexes. Existing columns, extensions and volumes are untouched. |
| [Audit](../scripts/audit/reproduce_baseline_claim.py) | Retained the four frozen baseline modules. Removed the obsolete HTTP app, Qdrant startup, broken downloader and duplicate evaluator. | The audit still scores 8/250 (3.2%). Its exit code of 1 rejects the original 100% claim. |
| [Evaluation](../nexus/rcaeval.py) | Removed the answer label from the service input, shared scoring across four engines, reused cached data and fixed JSON output. | The CLI reports exclusions, Brier score and expected calibration error. |
| [Configuration](../pyproject.toml) | Consolidated pytest and Docker dependencies, removed the embedding extra, and declared YAML and optional RCAEval dependencies. | The worker uses the configured lease duration with the previous effective default of 60 seconds. |

The project retains LangGraph checkpoints, the transactional outbox, Redis
Streams recovery, idempotency, fencing, OpenTelemetry propagation, sandbox
approvals and the synthetic leakage and renaming checks. These support
recovery, reproducibility or safe execution.

### Benchmark verification

The local RE2-OB cache contains 90 cases with metrics. The parser found a
usable signal in 83. All 83 result records matched the pre-cleanup run,
including the three baseline engines. The Bayesian engine abstained three times.

| Measure | Earlier documented run | Local run before and after |
| --- | ---: | ---: |
| Top-1 | 84.3% | 71/83 (85.5%) |
| Top-3 | 88.0% | 74/83 (89.2%) |
| Abstention | 6.0% | 3/83 (3.6%) |

The current Brier score is **0.2198** and 10-bin ECE is **0.0971**.
These measure calibration. No model fitting was performed.

Six delay cases and one packet-loss case produced no usable signal under
the filters. Counting those as misses gives **78.9% Top-1** and **82.2%
Top-3** over all 90 cases. The difference from the earlier documented
scores predates this cleanup. Its cause remains unverified.

### Size and testing

| Python source | Before | After | Net change |
| --- | ---: | ---: | ---: |
| Application and core engine | 16,227 | 14,479 | −1,748 |
| Historical baseline | 835 | 387 | −448 |
| Tests and audit script | 5,972 | 5,746 | −226 |
| **Total** | **23,034** | **20,612** | **−2,422 (10.5%)** |

Counts include comments and blank lines. Python files went from 97 to 83.

- The regular suite collected 352 tests across 24 files. 276 passed and 76 skipped.
- An isolated FastAPI run with temporary PostgreSQL 18 and FakeRedis passed
  all 43 API, workflow and telemetry tests. Twelve overlap with the regular
  run, giving **307 distinct passing tests** across both runs.
- A separate worker check exercised migration replay, runbook indexing, outbox
  delivery, simulated reclaim, duplicate delivery, PostgreSQL checkpoint
  reopening and rejection of a stale fencing token. One diagnosis and one
  pending action were recorded. No action was executed.
- The Python wheel built and Docker Compose configuration validated. The Docker
  engine was unavailable. The full container stack, real Redis recovery and
  live chaos scenarios remain unverified. No live model provider was called.

### Running this checkout

The existing system-wide editable install points to another checkout.
Use an isolated environment in this folder to avoid changing that install.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,agent,rcaeval]"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\nexus.exe evaluate --dataset rcaeval --json
.\.venv\Scripts\python.exe scripts/audit/reproduce_baseline_claim.py
```

Model explanations are opt-in. An explicit `NEXUS_LLM_PROVIDER` and its SDK
are required in the worker environment. Without them, the worker records a
deterministic summary. The removed judge settings have no effect. For an
existing deployment, finish in-flight investigations before replacing workers
because the graph changed. Migration of old in-flight checkpoints was not tested.
