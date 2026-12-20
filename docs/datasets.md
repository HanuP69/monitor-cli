# Datasets — provenance and how to use them

**Status:** Phase 8 research note · 2026-10-22
**Context:** `docs/claims-audit.md` §1.3, §G3

## 1. The problem with the inherited datasets

The repository shipped five JSON files under `datasets/` and labelled two of
them "GAIA Benchmark Suite" and "RCAEval Benchmark Suite". Neither is what
its name says:

| file | what it actually is | what its name implies |
|---|---|---|
| `benchmark_gaia.json` | 100 hand-authored records | the GAIA benchmark |
| `benchmark_rcaeval.json` | 100 hand-authored records | the RCAEval benchmark |
| `benchmark_real_traces.json` | 50 hand-authored records | production traces |
| `production-cluster-incident.json` | one hand-authored incident summary | a captured production incident |
| `production-rds-slow-query.json` | one hand-authored incident summary | a captured production incident |

The label is recoverable from the input: across all 250 benchmark records
there are 36 distinct metric-name sets and **none is associated with more
than one label**. A memorising 1-NN scores 50/50 on the held-out half of
both `benchmark_gaia.json` and `benchmark_rcaeval.json`. The full proof is
in `tests/test_datasets.py` and `scripts/audit/reproduce_baseline_claim.py`.

`datasets/MANIFEST.json` records the provenance of every file and is the
single source of truth for what may be claimed.

## 2. The real dataset: RCAEval

RCAEval is the right dataset for NEXUS. It is the only published benchmark
that has **real** (not synthetic) labelled incidents with metrics, logs and
traces, and it is what the inherited code was *pretending* to use.

| property | value |
|---|---|
| name | RCAEval: A Benchmark for Root Cause Analysis of Microservice Systems |
| paper | WWW 2025 companion, Pham et al. |
| arXiv | 2412.17015 |
| licence | **MIT** (explicitly stated on the Hugging Face page) |
| size | 3.4 GB (Hugging Face, Parquet) / 5.2 GB (Figshare, structured) |
| cases | **735** labelled failure cases |
| systems | Online Boutique (12 services), Sock Shop (15 services), Train Ticket (64 services) |
| fault types | 11: CPU, MEM, DISK, DELAY, LOSS, SOCK (RE1/RE2) and F1–F5 code-level (RE3) |
| telemetry | metrics, logs and traces, depending on the suite |
| labels | root cause service, root cause indicator (the specific metric or log) |

### The three suites

| suite | cases | systems | telemetry | what it is good for |
|---|---|---|---|---|
| RE1 | 375 | OB, SS, TT | metrics only | metric-based RCA, fast to iterate on |
| RE2 | 270 | OB, SS, TT | metrics + logs + traces | multi-source RCA, the interesting one |
| RE3 | 90 | OB, SS, TT | metrics + logs + traces | code-level faults, the hardest one |

## 3. Reproduce the RE2-OB evaluation

```bash
pip install -e ".[rcaeval]"
nexus evaluate --dataset rcaeval --json
```

The [adapter](../nexus/rcaeval.py) downloads `cases.parquet`, the metrics and
injection times into `~/.cache/nexus/rcaeval`. It reuses a complete cache.
It can read locally supplied logs if present. The run below used metrics only.

For each service metric, the adapter estimates its baseline from samples before
injection and checks the sample at index 60 after injection, or the final sample
if the series is shorter. The first anomalous service supplies the fallback
for unattributed logs. All four engines produce their answers before scoring
reads the ground-truth service. The case name and fault label stay out of the
diagnosis inputs.

## 4. Results and exclusions

The cached RE2-OB suite contained 90 cases. Seven lacked usable evidence under
the adapter filters. These were six delay cases and one loss case. The accuracy
denominator is 83, including three abstentions. Counting every exclusion as a
miss gives 71/90 (78.9%) Top-1 and 74/90 (82.2%) Top-3.

| Fault | Scored | Correct at rank 1 |
| --- | ---: | ---: |
| CPU | 15 | 15 |
| Disk | 15 | 15 |
| Memory | 15 | 15 |
| Socket | 15 | 15 |
| Delay | 9 | 4 |
| Loss | 14 | 7 |
| **Total** | **83** | **71** |

Top-1 was 85.5% and Top-3 was 89.2% (74/83). Brier score was 0.2198 and
10-bin ECE was 0.0971. Calibration evaluates the posterior even when the
engine abstains. Top-1 counts abstentions as misses. The earlier project report
recorded 84.3% and 88.0%. The cached run reproduced identical predictions
before and after the cleanup.

The separate synthetic suite exercises leakage and renaming checks. Its
generator shares assumptions with the engine. No comparison against other
published systems follows from these numbers.
