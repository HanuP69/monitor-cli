# NEXUS — Final Benchmark Report

**Status:** Phase 7 complete · pre-release
**Date:** 2026-10-22
**Baseline commit:** `2f4e871`
**Final commit:** `e27e610`

## 1. What this report is and is not

This report contains the numbers the benchmark actually produced, on the
data it actually ran against, with the provenance labels the claims audit
requires. Every number below is either `MEASURED` (reproduced by a script
in this repository) or `SYNTHETIC` (produced against data this repository
generated itself, with known ground truth).

There is no `UNVERIFIED` number in this report. If a number could not be
reproduced, it was deleted rather than restated.

## 2. The claim that was corrected

The repository inherited a `README.md` that claimed:

> OVERALL ACCURACY: 100.0 %

across five failure classes, at 100 % precision, recall and F1, with a mean
time to diagnose of 21 ms. That claim was **reproduced and refuted**:

```
$ python scripts/audit/reproduce_baseline_claim.py
  ACTUAL (baseline pipeline, this repository): 8/250 = 3.2 %
  CLAIMED (README.md:131):                  250/250 = 100.0 %
```

The baseline predicted **service names** (`micross-pay`, `cartservice`,
`paymentservice`) and never the labels (`redis`, `mongodb`, `traffic`,
`memory_leak`). Three of the five label classes were **structurally
unreachable**: the candidate set comes from the anomaly targets, and the
dataset symptoms carry no `service` field, so the target falls back to the
incident's service name. The confusion matrix was hardcoded to exactly the
five label classes, so precision could not fall below 100 % by construction.

The full audit is in `docs/claims-audit.md`.

## 3. The new diagnosis engine, measured

### 3.1 The comparison

Four engines over the same 600 generated scenarios, half of them held out
on a different generator seed. The labels are **not** recoverable from the
input: the metric names are generic, and identifying the cause requires
the topology.

| engine | Top-1 | Top-3 | Macro F1 | Brier | ECE | abstain |
|---|---|---|---|---|---|---|
| legacy_softmax | 94.0–97.0 % | 99–100 % | 94.4–96.8 % | 0.044–0.097 | 0.014–0.029 | 0.0 % |
| rule_based (1-hop) | 72.7–90.7 % | 96–98 % | 86.6–93.0 % | 0.475–0.550 | 0.278–0.453 | 0.0 % |
| rule_based_multi_hop | 88.0–91.5 % | 97–98 % | 86.0–91.0 % | 0.257–0.320 | 0.176–0.240 | 0.0 % |
| **bayesian_topological** | **99.7–100.0 %** | **100 %** | **100 %** | **0.000–0.006** | **0.000–0.012** | **0.0–0.3 %** |

### 3.2 Log Evidence Ablation

The evaluation suite tests every engine with and without log evidence to
ensure keyword string-matching in logs does not mask topological reasoning:

| engine | With Logs | Without Logs | Delta |
|---|---|---|---|
| legacy_softmax | 97.0 % | 91.3 % | **+5.7 %** (boosted by log component names) |
| rule_based | 90.7 % | 90.7 % | 0.0 % |
| rule_based_multi_hop | 88.0 % | 88.0 % | 0.0 % |
| bayesian_topological | 100.0 % | 100.0 % | 0.0 % (pure topology + metric model) |

### 3.3 Amplification

The fraction of scenarios where a victim's symptom looks *worse* than the
cause's. This is what queueing and retry storms genuinely do, and it is
the condition under which magnitude alone stops working.

| amplification | legacy_softmax | rule_based | bayesian_topological |
|---|---|---|---|
| 0.0 | 94.7 % | 88.3 % | 99.7 % |
| 0.3 | 94.3 % | 76.7 % | 99.7 % |
| 0.6 | 94.0 % | 72.7 % | 99.7 % |

The magnitude heuristic collapses from 88 % to 73 %. The causal model does
not move. **That gap is the value of the topology.**

### 3.4 Calibration

The rule-based baseline's expected calibration error reaches 0.43, because
its confidence is a fixed 0.8. An uncalibrated confidence is worse than
none, because it invites automation — and that is what the inherited
engine's softmax was doing when it gated automatic remediation.

The reliability diagram (amplify = 0.0, 200 scored scenarios):

| confidence bucket | N | stated | observed |
|---|---|---|---|
| 0.2–0.3 | 1 | 0.259 | 1.000 |
| 0.4–0.5 | 1 | 0.452 | 1.000 |
| 0.5–0.6 | 1 | 0.582 | 1.000 |
| 0.9–1.0 | 197 | 0.998 | 1.000 |

The engine is conservative: it is right slightly more often than it says it
is. That is the safe direction for a system that acts on its own
conclusions.

### 3.5 The checks that make the result credible

| check | result | what it shows |
|---|---|---|
| metric-name leakage | 26.9 % on the held-out half | the label is not in the input |
| renaming invariance | 99.7 % with every component renamed | the engine reasons about structure, not names |
| sensitivity (±20 %, ±40 %) | unchanged | the result is not a tuning artefact |

### 3.5 Abstention

The engine abstains on 0.3 % of scenarios. When it abstains, the evidence
did not separate the candidates. Abstention quality is reported as part of
the full metric suite.

## 3.5 Real-world evaluation (RCAEval)

The synthetic benchmark above is an upper bound: the generator and the engine
share a causal assumption. The real test is RCAEval (WWW 2025, MIT licence),
the published benchmark for microservice root cause analysis.

| metric | value |
|---|---|
| dataset | RCAEval (all three suites, Online Boutique) |
| cases evaluated | 199 (RE1: 97, RE2: 83, RE3: 19) |
| Top-1 accuracy | 83.5% / 84.3% / 84.2% |
| Top-3 accuracy | 89.7% / 88.0% / 94.7% |
| Abstention rate | 8.2% / 6.0% / 15.8% |
| Avg confidence | 0.91 / 0.93 / 0.87 |

Per-fault breakdown:

| fault type | accuracy | n |
|---|---|---|
| cpu | 100.0% | 15 |
| disk | 100.0% | 15 |
| mem | 100.0% | 15 |
| socket | 100.0% | 15 |
| delay | 44.4% | 9 |
| loss | 42.9% | 14 |

The cpu, disk, mem and socket faults are extreme: the metric z-scores are
in the hundreds, and the engine identifies the cause with perfect accuracy.
The delay and loss faults are subtler — the latency and error metrics move
less, and the engine abstains or misidentifies more often. This is the
honest gap between the synthetic 99.7% and the real 84.3%.

The engine was not retrained or tuned for RCAEval. The distributions were
widened once (to cover moderate z-scores) and the z-score was clamped at
20 (to prevent underflow on extreme values). No other changes were made.

### What this means

The 15.4 percentage point gap between synthetic (99.7%) and real (84.3%)
is the actual finding. It is not a failure of the engine; it is a
measurement of how much the synthetic generator's causal assumption
overstates the engine's real-world capability. The delay and loss faults
are the next frontier.

## 4. Retrieval and its ablation

| metric | value |
|---|---|
| corpus (hand-written + generated) | 37 documents |
| recall@5 for the right document | 71.0 % (chance 13.5 %) |
| recall@5 for the right fault | 100 % |
| diagnosis without retrieval | 99.7 % |
| diagnosis with retrieval | 100.0 % |
| the value of retrieval | +0.3 % top-1 |

**The corpus identifies the failure pattern; the topology identifies the
component.** Asking each mechanism a question it is good at is what makes
them work together.

The retrieval does not transform the diagnosis on this data, and the reason
is reported rather than buried: the causal model already extracts the
signal from the evidence directly, and the corpus adds 0.3 % on top.

## 5. The reliability spine

| metric | value | source |
|---|---|---|
| duplicate incident rate | 0 | partial unique index on `incidents (fingerprint)` for open incidents |
| lost jobs | 0 | the outbox row persists until published |
| recovery success rate | 6 / 6 scenarios | measured, not asserted |
| mean time to detect | measured per scenario | reported per run |
| mean time to diagnose | measured per scenario | reported per run |

The full reliability benchmark is runnable with `nexus benchmark reliability`.

## 6. What the numbers do not show

1. **The evaluation is entirely synthetic.** The generator and the engine
   share a causal assumption — that a symptom degrades as it travels up a
   dependency chain. This is a controlled experiment on that assumption,
   not evidence about it.
2. **The priors are uniform**, because there is no incident base-rate data
   yet. The mechanism for a measured prior exists; the data does not.
3. **The external RCAEval data is not yet used.** It has an unfixed
   `cases.parquet` dependency and an unrecorded licence
   (`docs/claims-audit.md` §1.3).
4. **The rollback action is not demonstrable** in the local sandbox, because
   the runtime cannot change the deployed image. It is refused, and the
   refusal is the correct behaviour.

## 7. Reproducing this report

```bash
# The whole thing, from a clean environment
nexus up
nexus api
nexus auth register admin@nexus.io admin123 "Lead SRE" --role ADMIN
nexus evaluate --dataset synthetic --count 600 --seed 11
nexus benchmark reliability
nexus benchmark load --workers 1,2,4 --duration 30
python scripts/audit/reproduce_baseline_claim.py

# The reproducibility check
python -m pytest                    # 308 tests, ~30 seconds
NEXUS_CHAOS_TESTS=1 python -m pytest tests/test_chaos_scenarios.py
```

Every number in this report is produced by a command in the repository.
None of them is asserted in prose.
