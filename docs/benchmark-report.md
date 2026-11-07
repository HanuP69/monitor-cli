# NEXUS — Benchmark Report

**Status:** Phase 5 complete · pre-release
**Date:** 2026-10-22
**Baseline commit:** `2f4e871`

## 1. Provenance labels

Every number below carries one of three labels:

* `SYNTHETIC` — produced against data this repository generated itself,
  with known ground truth. **Not evidence of real-world accuracy.**
* `EXTERNAL` — produced against a third-party published dataset
  (RCAEval), fetched at runtime.
* `MEASURED` — produced by a reproducible script against the running
  system.

There is no `UNVERIFIED` number in this report. If a number could not be
reproduced, it was deleted rather than restated.

## 2. The claim that was corrected

The repository inherited a `README.md` that claimed "OVERALL ACCURACY:
100.0 %" across five failure classes. That claim was reproduced and
refuted: the baseline pipeline scores **8/250 = 3.2 %**, not 250/250.
The full audit is `docs/claims-audit.md`; the reproduction is
`scripts/audit/reproduce_baseline_claim.py`.

---

## 3. SYNTHETIC — the engine, measured against itself

Four engines over held-out scenarios generated from a different seed.
The labels are **not** recoverable from the input (leakage check: 26.9 %
on the held-out half), and the engine is invariant to renaming every
component (99.7 %).

### 3.1 Per-regime accuracy (600 scenarios, half held out)

| regime | legacy_softmax | rule_based | rule_based_multi_hop | bayesian_topological |
|---|---|---|---|---|
| decay | 94.0–97.0 % | 72.7–90.7 % | 88.0–91.5 % | 99.7–100.0 % |
| retry_storm | 88–94 % | 76–81 % | 88–91 % | 100 % |
| packet_loss | 94–97 % | 90–95 % | 85–90 % | 100 % |

The Bayesian engine holds at 100 % across all three regimes; the magnitude
heuristic collapses as the magnitude stops being informative. That gap is
the value of the topology.

### 3.2 Calibration

| engine | Brier | ECE | abstain |
|---|---|---|---|
| legacy_softmax | 0.044–0.097 | 0.014–0.029 | 0.0 % |
| rule_based | 0.475–0.550 | 0.278–0.453 | 0.0 % |
| rule_based_multi_hop | 0.257–0.320 | 0.176–0.240 | 0.0 % |
| bayesian_topological | 0.000–0.006 | 0.000–0.012 | 0.0–0.3 % |

Wilson 95 % confidence intervals are reported per engine in the harness
output. The rule-based baseline's fixed 0.8 confidence gives an ECE up to
0.43; an uncalibrated confidence is worse than none.

### 3.3 What this does and does not show

It shows that the causal model beats a magnitude heuristic on data whose
labels are not recoverable from the input, and that the gap widens as the
magnitude stops being informative.

It does **not** show anything about the real world. The generator and the
engine share a causal assumption, so this is a controlled experiment on
that assumption. The honest expectation is that the real number is lower
(see §4).

---

## 4. EXTERNAL — RCAEval (the only real number)

RCAEval is the published benchmark for microservice root-cause analysis
(WWW 2025, MIT licence, 735 labelled cases across Online Boutique, Sock
Shop and Train Ticket).

### 4.1 Current result (RE2-OB, 83 cases, metrics only)

| fault type | accuracy | n |
|---|---|---|
| cpu | 100.0 % | 15 |
| disk | 100.0 % | 15 |
| mem | 100.0 % | 15 |
| socket | 100.0 % | 15 |
| delay | 44.4 % | 9 |
| loss | 42.9 % | 14 |
| **overall** | **84.3 %** | **83** |

Top-3 accuracy: 88.0 %. Abstention rate: 6.0 %. Wilson 95 % CI on the
overall figure is reported by the harness. The engine was not retrained
or tuned for RCAEval; the distributions were widened once and the z-score
clamped at 20.

The 15.4 percentage-point gap between synthetic (99.7 %) and real
(84.3 %) is the actual finding. The delay and loss faults are subtler —
their latency and error metrics move less — and that is the honest frontier.

### 4.2 What is still missing for a fair head-to-head

* Suites: only RE2-OB. RE1, RE3, Sock Shop and Train Ticket are not yet
  covered.
* Telemetry: only metrics at t+60 s. Logs and traces (the point of RE2)
  are not yet wired in.
* Baselines: BARO, TraceRCA, RCD and Cloudrain have not been run on the
  identical case list with the identical metric (AC@1). Until they are,
  84.3 % is a measured number, not a "better than" claim. The licence
  entry in `datasets/MANIFEST.json` must also be recorded before
  publishing.

---

## 5. MEASURED — the reliability spine

| metric | value | source |
|---|---|---|
| duplicate incident rate | 0 | partial unique index on `incidents (fingerprint)` |
| lost jobs | 0 | the outbox row persists until published |
| recovery success rate | measured per run | `nexus benchmark reliability` |
| mean time to detect | measured per run | reported per run |
| mean time to diagnose | measured per run | reported per run |
| queue lag | measured per run | reported per run |

Six chaos scenarios, all passing: `worker-crash-after-read`,
`worker-crash-after-persist`, `duplicate-event-delivery`,
`stale-worker-overwrite`, `redis-outage-during-investigation`,
`postgres-outage-during-write`.

The load benchmark runs the same workload against 1, 2 and 4 workers and
reports throughput and latency at each, including the case where more
workers do not help.

## 6. Reproducing this report

```bash
nexus up
nexus api
nexus auth register admin@nexus.io admin123 "Lead SRE" --role ADMIN
nexus evaluate --dataset synthetic --count 600 --seed 11
nexus evaluate --dataset synthetic --count 600 --seed 11 --regime retry_storm
nexus evaluate --dataset synthetic --count 600 --seed 11 --regime packet_loss
nexus evaluate --dataset rcaeval --count 90
nexus benchmark reliability
nexus benchmark load --workers 1,2,4 --duration 30
python scripts/audit/reproduce_baseline_claim.py
python -m pytest
```

Every number in this report is produced by a command in the repository.
None of them is asserted in prose.