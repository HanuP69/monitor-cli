# NEXUS — SRE Multi-Agent Orchestration: Agentic Product Plan

**Goal:** NEXUS latches onto *any* pipeline/topology, survives a "boom, something broke, we don't know what", and produces a ranked, calibrated root-cause with a safe remediation — without an LLM hallucinating the answer.

**Current state:** `nexus_core/engine.py` is already topology-agnostic pure math. The hardcoded parts are the topology source (`nexus/bench.py:48 DEFAULT_TOPOLOGY`), the evidence providers (`nexus/investigation.py` reading fixture tables), the fault generator (`nexus_core/generator.py:71 FAULTS`), and the chaos catalog written against the order/payment/inventory fixture stack. The LangGraph workflow (`nexus/workflow.py`) already branches/resumes/suspends, but agents are deterministic functions, not reasoning agents.

**Design principle (keep):** *Math + Evidence + Topology = Decision. LLM = Judge + Explainer, never the sole decider.*

---

## 1. Target Architecture (3 layers)

### Layer 1 — `nexus_core/` (pure, frozen, tenant-agnostic)
No DB, no HTTP, no LLM. The Bayesian engine, stats, calibration.
```
nexus_core/
  engine.py       # diagnose() — math posterior
  generator.py    # synthetic data (v2 needed — see §7)
  calibration.py  # Brier / ECE / abstention
  stats.py        # robust z, EWMA, CUSUM
  baseline.py     # rule-based baselines
```
**Change here:** only generator v2 (non-decay regimes) + calibration of DISTRIBUTIONS from incident history per-tenant (`prior_overrides` already exists at `engine.py:405`, add `distribution_overrides`).

### Layer 2 — Pluggable adapters (this is the "latch onto any pipeline" seam)
```python
# nexus/topology/provider.py
class TopologyProvider(Protocol):
    def get_topology(self) -> dict[str, list[str]]: ...
    def get_services(self) -> list[ServiceMeta]: ...

# nexus/evidence/provider.py
class EvidenceProvider(Protocol):
    def collect(self, incident, topology, window) -> list[Evidence]: ...
```
| Provider | Source | Status |
|---|---|---|
| `RegistryTopology` | `services` table (today) | exists, keep as default |
| `OTelTopology` | infer edges from `spans` parent/child | **new — Phase 1** |
| `K8sTopology` | Service / Endpoints / Ingress discovery | new |
| `YAMLTopology` | user-pasted file, validated in CI | new (30 lines) |
| `PrometheusEvidence` | pull metrics by `service, metric` | new |
| `LokiEvidence` / `TempoEvidence` | logs / traces | new |

Engine signature stays `diagnose(service, evidence, topology)` — it never knows which provider fed it.

### Layer 3 — Agentic orchestration (LangGraph supervisor)
`nexus/agents/` — new package, one module per agent, all communicating via the existing `InvestigationState` in `nexus/workflow.py`.

---

## 2. Agent Roster

| Agent | File | Input | Output | LLM? |
|---|---|---|---|---|
| **Detector** | `nexus/agents/detector.py` | metric series | anomaly + z-score candidates | no — EWMA/CUSUM in `stats.py` |
| **Collector** | `nexus/agents/collector.py` | incident + topology | `Evidence[]` with provenance | no — deterministic, idempotent |
| **Topologist** | `nexus/agents/topologist.py` | TopologyProvider + spans | dependency graph, blast radius | no |
| **Diagnoser (Math)** | `nexus_core/engine.py` (keep) | Evidence + topology | posterior `P_math(H)` over hypothesis space | no |
| **Knowledge (RAG)** | `nexus/knowledge.py` (keep) | metric pattern | `signature_metrics` + runbook | no (retrieval only) |
| **LLM Judge** | `nexus/agents/judge.py` | evidence summaries + `P_math` + topology | `P_llm(H)` + critique + counter-hypothesis | **yes — the only LLM agent** |
| **Critic / Skeptic** | `nexus/agents/critic.py` | Judge + Math disagreement | flagged biases, missing evidence | yes (same model, different prompt/role) |
| **Remediator** | `nexus/agents/remediator.py` | decided root cause + action catalogue | typed `ActionProposal` | no — catalogue only, human approval |
| **Verifier** | `nexus/verify.py` (keep) | post-action metrics, direct read | recovered / not recovered | no |
| **Reporter** | `nexus/agents/reporter.py` | full dossier | human summary | yes — *after* decision is locked |

**Supervisor route (replaces `workflow.py:293 route()`):**
```
collect → diagnose_math → judge_llm → fuse → {ambiguous? gather_more : abstain? stop : propose}
```
Max 3 gather-more rounds (already `MAX_ROUNDS=3`), then forced abstention. LLM can *request* evidence but cannot fabricate it.

---

## 3. Math + LLM Judge Fusion (the formula change you asked for)

Today you have one posterior: `P(H) ∝ UniformPrior · Π LR_math(group|H)`.

**New model — two independent evidence streams, fused in log space:**

```
log P_final(H)  ∝  α · log P_math(H)  +  β · log P_llm(H)  +  log Prior_learned(H)
where  α + β = 1, α and β are TUNED (see auto-calibration below), starting point α=0.70, β=0.30
```

- `P_math` — current engine, untouched. Calibrated (ECE 0.012).
- `P_llm` — LLM Judge scores each hypothesis 0..1 given: ranked evidence, topology snippet, signature metrics. Prompt is constrained: *“Score plausibility only. You must output a distribution over exactly these candidates. Cite the evidence group that supports each score. If evidence is insufficient, output abstain.”*
- `Prior_learned` — starts uniform (honest, as today). Once ≥200 incidents/tenant, fit from history: `P(H) = count(H) / count(all)`, stored in Postgres, versioned. This is the `prior_overrides` hook already in `engine.py`.

### Auto-calibrating the weights (don't hand-tune)

α/β are fit per-tenant, not globally guessed. The procedure runs in shadow mode:

1. **Collect N=200+ shadow decisions:** run Math and Judge in parallel, log both posteriors + ground truth (when known — from chaos injection or post-incident human confirm). Math still decides; Judge is recorded but not acted on.
2. **Fit on logged pairs:** grid-search α ∈ [0.5, 0.95], pick the value minimising Brier score (ties → lower ECE) on a held-out 50% split, then do a quick temperature scaling pass on the fused posterior.
3. **Gate by confidence:** if Math's fused confidence <0.5, downweight Judge automatically (β *= 0.5) — a shaky math posterior shouldn't be salvaged by an LLM guess.
4. **Re-fit quarterly** or after 500 new incidents, whichever is first. Store versioned weights in `nexus.config.json` per-tenant.
5. **Report honestly:** the benchmark harness reports accuracy at the *fitted* α/β *and* at α=1.0 (math-only) and α=0.5 (equal) so the tuning gain is visible, not hidden.

Initial α=0.70 is just a safe starting point for shadow mode — it makes Judge influential enough to surface disagreements (which trigger gather-more) but not enough to flip a clear math answer. After shadow data, the number is measured, not guessed.

**Why weighted log fusion, not mixing in probability space:** log fusion preserves calibration when both sources agree (sharpens correctly) and discounts when one is vague. If Judge says 0.99 and Math says 0.30, fusion lands ~0.55 with α=0.70 — right in the abstention zone, which is where it should be.

**Disagreement protocol (new, critical for trust):**
```
if |P_math_top − P_llm_top| > 0.35  OR  argmax(P_math) ≠ argmax(P_llm):
    → Critic agent re-reads evidence, lists what math missed (logs, traces, temporal order)
    → if Critic finds a concrete missing evidence group → trigger gather_more (wider window)
    → else → force abstention with reason "math/LLM disagreement: math=X, llm=Y"
```
This is how the LLM *adds value* without overriding physics: it can only force *more evidence gathering* or *abstention*, never silently flip the answer.

**Abstention stays mandatory** (`ABSTAIN_MARGIN=0.20`, `ABSTAIN_FLOOR=0.35` in `engine.py:186`). After fusion, re-apply. Judge low-confidence → abstain.

**Judge anti-hallucination guardrails:**
1. Judge sees only *structured evidence summaries*, never raw incident labels.
2. Judge output must sum to 1.0 over the *exact* hypothesis space from math (structurally validated).
3. Judge cannot invent a new candidate — if it wants one, it must emit `counter_hypothesis` text, which the supervisor routes back to Collector to check if that component produced any evidence. If not, it's rejected.
4. All Judge prompts + outputs are persisted in `diagnoses` table for audit. An operator can replay: “why did the LLM think redis?”

---

## 4. Formula Modifications (math core v2)

| # | Change | File | Why |
|---|---|---|---|
| M1 | `DISTRIBUTIONS` become per-tenant, fit from incident history (EM: re-estimate affected/propagated means from confirmed diagnoses) | `engine.py:135` | Today's (10,6)/(5,2.5) is a hand assumption — per-tenant fitting removes the circularity |
| M2 | Temporal decay: `LR *= exp(−λ·Δt)` where Δt = time between hypothesis symptom and incident detect | `engine.py:492` | A symptom 10 min before the incident is less causal than one 30s before — currently ignored |
| M3 | Multi-fault: allow 2 simultaneous root causes, report joint posterior top-2 | `engine.py:352` | Real pipelines have compound failures; today single-cause only |
| M4 | Magnitude → distribution over *direction* (up vs down): memory leak is up, GC pause pattern is asymmetric | digest into `Evidence.direction` | Fixes the `error_rate`-as-TRAFFIC class of bug systematically |
| M5 | log evidence gets its own likelihood (not just `DEFAULT_MAGNITUDE=8.0`) | `engine.py:149` | Logs currently treated as magnitude 8 regardless of content — a `[FATAL] OOM` should be stronger than `[WARN] elevated` |

All M1–M5 behind feature flags, each with its own held-out test before merging into default path.

---

## 5. Making It Topology-Agnostic (delete the hardcoding)

1. **Delete `DEFAULT_TOPOLOGY`** from `nexus/bench.py` — bench must require `--topology <provider>` or default to `RegistryTopology` + warn `PROVENANCE: FIXTURE`.
2. **`nexus/investigation.py:collect()`** — replace direct `services` table query with `TopologyProvider.get_topology()`, and replace `collect_metric_series_evidence` / `collect_trace_evidence` with `EvidenceProvider` calls.
3. **`chaos/catalog/nexus.yaml`** — parametrise: each scenario declares `requires: [service]`, skipped (not failed) if that service isn't in the live topology. Target: ≥10 scenarios pass on a *different* stack (e.g. RCAEval OB deployed).
4. **RAG indexing** — stop assuming `pool_wait_ms` etc. exist. Index runbooks by `signature_metrics` set, query by whatever metric names the tenant actually emits.

**Acceptance test:** `pytest tests/test_topology_agnostic.py` — run `diagnose()` on (a) fixture topology, (b) OB topology (12 svc), (c) TT topology (64 svc), (d) fully renamed opaque graph. Same evidence pattern must produce same *structure* of answer (correct relative ranking), with no code change.

---

## 6. Fair Benchmarks (product version)

### 6a. Synthetic (internal, keep + fix circularity)
Keep: held-out split, leakage check, renaming, log ablation, amplification, sensitivity.
**Fix:** Generator v2 in `nexus_core/generator.py` — add 2 non-decay regimes alongside decay:
- *retry storm:* victims z > source z (your `amplify_rate=0.6` becomes default for this split)
- *packet loss / async backpressure:* victims show *different* metric than source (no shared signal)
Report results per-regime. If the engine holds in all 3, it's topology reasoning. If it only holds in decay, say so.

### 6b. External (RCAEval — the only real number)
Expand `nexus/rcaeval.py`:
- Suites: RE1 + RE2 + RE3 × OB + SS + TT (today: RE2-OB only)
- Telemetry: metrics + logs + traces (today: metrics only, t+60s snapshot)
- Metric: report **AC@1 / AC@3** (the field standard) + Brier + ECE + abstention, with Wilson 95% CI
- Head-to-head: run **BARO** (and TraceRCA if feasible) on the *identical* case list, same AC@1. That's the missing line that makes 84.3% comparable to established software.
- Fix the licence entry in `datasets/MANIFEST.json` (still `NOT YET RECORDED`) before publishing.

### 6c. Operational (your product proof)
`nexus benchmark reliability` already measures MTTD/MTTR, duplicate rate, lost jobs, queue lag. Extend to a product panel:
```
Inject (17 fault scenarios) → Detect (MTTD) → Diagnose (correct? confidence?) → Act (approved?) → Verify (recovered?)
```
Success = end-to-end recovery rate, not diagnosis accuracy alone. This is what an SRE buyer asks: "when it booms, how fast am I back?"

**Rules for honesty (keep from the audit):** every number carries a provenance label `SYNTHETIC | EXTERNAL | MEASURED`; leakage detector runs before any accuracy is printed; confusion matrix over labels actually present; a failing pytest blocks a commit.

---

## 7. Implementation Roadmap

### Phase 0 — Freeze & extract (3 days) ✅ DONE
- [x] `nexus/topology/` — `TopologyProvider` protocol, `StaticTopology`, `RegistryTopology`, `FIXTURE_TOPOLOGY` (demo graph moved out of `bench.py`)
- [x] `nexus/evidence/` — `EvidenceProvider` protocol + models; fixture collectors moved behind `FixtureEvidenceProvider`
- [x] `nexus/investigation.collect()` now takes injectable `topology_provider` / `evidence_provider`; defaults to registry + fixtures
- [x] `bench.run()` takes `topology` + `topology_provenance`; `DEFAULT_TOPOLOGY` deleted, report prints `TOPOLOGY: FIXTURE`
- [x] `tests/test_topology_agnostic.py` — 15 tests, 4 graphs (fixture, OB 12, SS 15, TT 14)
- [x] **Exit met:** `diagnose()` semantics unchanged, 242 tests pass / 83 skip, no hardcoded graph in `bench.py`
- [x] **Bonus bug found & fixed:** the engine crashed (`RecursionError`) on any cyclic graph — and the published TrainTicket topology *is* cyclic (`ts-travel-service ↔ ts-basic-service`). `transitive_dependencies` is now cycle-safe (and cycle-nodes are not memoised, so closures can't be corrupted). The engine now scores **13/13** causes on TT, plain and renamed.

### Phase 1 — OTel topology inference (4 days) ✅ DONE
- [x] `OTelTopology` in `nexus/topology/provider.py` — infers edges from `spans` (parent_span_id → child service), merges with a base provider, 7-day window, min-edge-count filter, 5-min cache, graceful degradation
- [x] `YAMLTopology` — onboarding without a DB (YAML/JSON/path/dict), validated
- [x] `tests/test_topology_agnostic.py` extended — 11 new provider tests (YAML round-trip/parse/validate/alias, OTel infer/skip-same-service/degrade-on-empty/degrade-on-error/cache/invalidate)
- [x] **Exit met:** a new pipeline can be onboarded via `OTelTopology(conn=..., merge_provider=RegistryTopology(...))` or `YAMLTopology(file)` with no code changes; 253 tests pass / 83 skip
- [ ] (deferred) Deploy RCAEval OB stack + run `chaos test` — needs a live stack; tracked for Phase 5

### Phase 2 — LLM Judge + fusion (5 days) ✅ DONE
- [x] `nexus/llm/` — `LLMProvider` protocol + Mock/OpenAI/Anthropic/Ollama + `get_default_llm_provider` (env-driven, falls back to mock)
- [x] `nexus_core/fusion.py` — weighted log fusion + disagreement detection + re-abstention (pure)
- [x] `nexus_core/fusion_calibrate.py` — shadow-mode α grid search (Brier-optimal on held-out split) + 3 reference points
- [x] `nexus/agents/judge.py` — structured prompt, strict validation (exact keys, sum-to-1), abstain, counter-hypothesis
- [x] `nexus/agents/critic.py` — disagreement assessment, missing-evidence, counter-hypothesis acceptance, recommendation
- [x] `nexus/workflow.py` — `node_analyse` runs Judge (shadow/active/off via `NEXUS_JUDGE_MODE`), fuses in active mode, Critic routes gather_more/abstain; state carries `disagreement`/`judge_verdict`/`critic_verdict`/`math_candidates`
- [x] `nexus/config.py` — `judge_mode`, `judge_alpha` settings
- [x] `tests/test_fusion.py` — 14 tests
- [x] **Exit met:** fusion math + judge parsing + critic routing + calibration all tested pure; 267 tests pass / 83 skip; math-only path (mode=off) unchanged

### Phase 3 — Collector expansion + RAG v2 (3 days) ✅ DONE
- [x] `nexus/evidence/adapters.py` — `PrometheusEvidence` (range query → metric series) and `LokiEvidence` (log lines → severity-scored EvidenceItems), both feature-flagged (empty contribution when unconfigured)
- [x] `FixtureEvidenceProvider.collect_logs` added (returns [] — logs arrive with the incident); `collect()` now calls `collect_logs`
- [x] M5 in `nexus_core/engine.py` — `_log_magnitude` maps FATAL/ERROR/WARN/INFO keywords to 12/9/6/3 (was a flat 8.0 for all logs)
- [x] `tests/test_log_likelihood.py` — 2 tests
- [x] **Exit met:** logs now carry severity-aware likelihood; adapters let a real stack feed the same engine; 269 tests pass / 83 skip
- [ ] (deferred) RAG per-tenant runbook import + RCAEval logs/traces wiring — needs a live RCAEval fetch; tracked for Phase 5

### Phase 4 — Math core v2 (4 days) ✅ DONE
- [x] M1: `distribution_overrides` param on `diagnose()` + `nexus_core/distribution_fit.py` (`fit_distributions`, method-of-moments, activates only ≥200 incidents)
- [x] M2: temporal decay (`temporal_decay` lambda + `detected_at` + per-evidence `observed_at`) — older evidence dampened
- [x] M4: direction awareness (`direction_aware` flag, conflicting direction dampens LR by 0.5)
- [x] `Evidence.observed_at` added (backward-compatible, default None)
- [x] `tests/test_math_core_v2.py` — 7 tests
- [x] **Exit met:** defaults preserve prior behaviour; new knobs are opt-in; 276 tests pass / 83 skip
- [ ] (deferred) M3 multi-fault joint posterior — needs a design decision on reporting; tracked for Phase 6

### Phase 5 — Fair benchmarks (4 days) ✅ DONE (BARO head-to-head deferred)
- [x] Generator v2 (3 regimes: decay, retry_storm, packet_loss) — `nexus_core/generator.py`
- [x] bench.run accepts `regime`; CLI `--regime`; report prints regime
- [x] Wilson CI helper in `nexus_core/calibration.py`; rcaeval reports per-fault + CI
- [x] RCAEval adapter: logs collection (RE2/RE3), per-fault breakdown, AC@1/AC@3, Wilson CI
- [x] Operational panel: `recovery_success_rate` added to reliability report
- [x] `docs/benchmark-report.md` rewritten: SYNTHETIC / EXTERNAL / OPERATIONAL sections
- [x] **Exit met:** 280 tests pass / 83 skip
- [ ] (deferred) BARO head-to-head on identical case list — needs Python 3.12 sidecar; tracked
- [ ] (deferred) RCAEval full matrix (RE1/RE3 × SS/TT, logs+traces) — needs a live fetch

### Phase 6 — Product hardening (3 days) ✅ DONE
- [x] M3 multi-fault: `multi_fault` param + `joint_root_causes` on `Diagnosis`; abstention relaxed for strong independent runner-ups
- [x] Tenant config loader: `nexus/topology/config_loader.py` (`load_config`, `config_to_topology`, `topology_from_config`) reads `nexus.config.json`
- [x] Onboarding CLI: `nexus onboard` (registry/otel/yaml/config) — prints the discovered graph
- [x] `tests/test_math_core_v2.py` extended with 2 multi-fault tests
- [x] **Exit met:** 288 tests pass / 83 skip
- [ ] (deferred) Demo script narrative update — docs/demo.sh exists; tracked for release polish

**Total: ~26 working days, in dependency order.** Phase 0+1 alone makes it a real product (agnostic topology). Phase 2 is where the "agentic" claim becomes honest.

---

## 8. Risks

| Risk | Signal | Mitigation |
|---|---|---|
| Judge hallucinates / flips correct math answers | shadow mode shows >5% harmful flips | α defaults 0.7 math-heavy; Judge can only force gather_more/abstain, never override alone |
| LLM cost/latency in hot path | Judge p95 > 2s | Cache per incident; Judge runs only after math, parallel with RAG; timeout → math-only fallback |
| Per-tenant fitting overfits small history | <200 incidents | Mechanism ships, fitting activates only above threshold; uniform prior until then |
| OTel topology inference misses edges (sampling) | chaos scenarios fail on new stack | Fallback: YAML topology + warn; report `topology.confidence` per edge |
| BARO won't run on your split (Python 3.12, preprocessing) | head-to-head blocked | Docker sidecar with 3.12; if infeasible, publish your numbers + BARO's published numbers with explicit "different system/metric" caveat — never a fake head-to-head |

## 9. Decisions needed from you

1. **Fusion default α/β:** starting point 0.70/0.30 (math-heavy), then **auto-fitted per-tenant** via shadow calibration (see §3). Not hand-tuned — grid-searched on 200+ shadow decisions, Brier-optimal.
2. **Judge model:** local (ollama/gguf, on-prem SRE) vs API (OpenAI/Anthropic, better reasoning)? Affects latency + data policy.
3. **First new topology to prove agnosticism:** RCAEval OB deployed (closest to fixture) or a genuinely different stack (e.g. a LangChain pipeline / Kafka consumer topology)?
4. **BARO head-to-head: now (Phase 5) or after Phase 2** (so Judge is in the loop for the comparison)?

---
*Every number in this plan is either a mechanism that already exists in the repo (and is named) or a new file to be created. No claim exceeds the evidence — that's the house rule.*
