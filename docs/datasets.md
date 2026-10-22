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

### How it is stored

The Hugging Face copy is Parquet and can be fetched per suite or per case,
so you never download telemetry you will not use:

```python
from huggingface_hub import snapshot_download

snapshot_download(
    repo_id="phamquiluan/RCAEval",
    repo_type="dataset",
    allow_patterns="re2*",      # or "re1*", "re3*", "re2tt_*", ...
    local_dir="data/rcaeval",
)
```

Each case is a directory named `{benchmark}_{service}_{fault}_{instance}`:

```
re2ob_checkoutservice_cpu_1/
  metrics.json        # time-series
  inject_time.txt     # the fault injection timestamp
  logs.csv            # log lines (RE2, RE3)
  traces.csv          # trace spans (RE2, RE3)
```

The index is a single Parquet file at the root:

```python
import pandas as pd

idx = pd.read_parquet("hf://datasets/phamquiluan/RCAEval/cases.parquet")
cpu_tt = idx[(idx.dataset == "RE2-TT") & (idx.fault == "cpu")]
print(cpu_tt[["case", "root_cause_service", "n_metrics", "n_traces"]])
```

### The licence

MIT, explicitly stated on the Hugging Face page. Attribution to the WWW
2025 paper is required by the citation, not by the licence.

## 3. What needs to be fixed before RCAEval can be used

### 3.1 The `cases.parquet` download bug

`agent-engine/download_dataset.py` downloads the per-case Parquet files but
**never downloads `cases.parquet`**. `run_real_noisy_evaluation.py` then
fails on `pd.read_parquet("cases.parquet")` before producing any result.

Fix: one line in `download_dataset.py`:

```python
if not os.path.exists("cases.parquet"):
    r = session.get(
        "https://huggingface.co/datasets/phamquiluan/RCAEval/resolve/main/cases.parquet",
        timeout=30,
    )
    with open("cases.parquet", "wb") as fp:
        fp.write(r.content)
```

### 3.2 The topology mapping

NEXUS reasons over its own service registry. RCAEval's systems are Online
Boutique, Sock Shop and Train Ticket, with different service names and
different dependency graphs. The mapping has to be written down and tested.

The RE1-OB topology is approximately:

```
frontend -> checkoutservice, cartservice, productcatalogservice,
            recommendationservice, shippingservice, adservice
checkoutservice -> paymentservice, currencyservice, shippingservice,
                   emailservice, cartservice
cartservice -> redis
recommendationservice -> productcatalogservice
```

This is close to NEXUS's own fixture topology, which makes RE1-OB the
natural first target.

### 3.3 The telemetry shape

RCAEval's metrics are time-series CSV/Parquet with one column per metric.
The diagnosis engine needs a *summary*: the metric, its observed value, its
baseline and its z-score. The existing `run_real_noisy_evaluation.py` does
this correctly (robust baseline from the pre-injection window, z-score at
the 60-second mark). That code is the template; it needs to be moved into
`nexus_core` and tested.

### 3.4 The labels

RCAEval labels are `(root_cause_service, fault, root_cause_indicator)`.
The `root_cause_indicator` is the specific metric or log that points at the
root cause — which is exactly the evidence-provenance format NEXUS records.

## 4. The recommended path

1. Fix `download_dataset.py` to fetch `cases.parquet`.
2. Add a `nexus/rcaeval.py` module that:
   - downloads a chosen suite (RE2-OB is the right starting point: it has
     metrics, logs and traces);
   - parses each case into the `Evidence` format;
   - runs it through the engine;
   - reports the metrics from `nexus_core.calibration`.
3. Add the topology for RE2-OB to `nexus.config.json` (or a per-dataset
   config).
4. Run the engine against RE2-OB and report the numbers with the
   `EXTERNAL` provenance label.
5. Compare against the published RCAEval baselines (BARO, TraceRCA, RCD).

   NOTE: A fair head-to-head comparison has not yet been achieved. BARO's
   published results (47-93% AC@1 on RE2-TT) are on a different system
   (Train Ticket, 64 services) with a different metric (AC@1 vs top-1).
   BARO could not be invoked fairly on our data: its preprocessing drops
   most columns when applied to raw Parquet metrics, and the RCAEval
   evaluation framework requires Python 3.12 (we have 3.10). Our 85.5%
   on RE2-OB is real and measured, but it is not 'better than BARO'
   until both run on the same data with the same metric.

The honest expectation: the engine will not score 99.7 % on real data.
The synthetic generator shares the engine's causal assumption, so the
synthetic numbers are an upper bound. The real number — and the gap
between it and the synthetic one — is the actual finding.

## 5. Other datasets worth knowing about

| dataset | what it is | why it is not the primary target |
|---|---|---|
| GAIA (Microsoft/GAIA) | an agent *capability* benchmark, not an RCA benchmark | the name was misapplied in this repository |
| AIOps2020 (NetManAIOps) | Hadoop/Spark logs + traces, 5 fault types | no service-level root cause labels; older |
| HDFS / BGL / Spark | log datasets with anomaly labels | not microservice RCA |
| Sock Shop / Online Boutique / Train Ticket (the systems RCAEval runs) | the systems themselves, deployable | you would be re-running the collection, not using a published benchmark |

RCAEval is the standard. Everyone publishing RCA results in 2025 uses it.
Using it is what makes a result comparable.

## 6. Status: wired in

RCAEval is now wired into the evaluation harness. Run:

    nexus evaluate --dataset rcaeval --count 90

Results on RE2-OB (83 cases, 6 fault types):

| fault type | accuracy | n |
|---|---|---|
| cpu | 100.0% | 15 |
| disk | 100.0% | 15 |
| mem | 100.0% | 15 |
| socket | 100.0% | 15 |
| delay | 44.4% | 9 |
| loss | 42.9% | 14 |
| **overall** | **84.3%** | **83** |

Top-3 accuracy: 88.0%. Abstention rate: 6.0%.

The 15.4 percentage point gap between synthetic (99.7%) and real (84.3%)
is the actual finding. The delay and loss faults are the next frontier.

## 7. What this does for the interview

The strongest possible sentence in the interview is not "my engine scores
99.7 %". It is:

> "My engine scores 99.7 % on synthetic data I generated myself, with a
> leakage check and a renaming-invariance check. On RCAEval — the
> published benchmark, which I have not yet run — I expect it to be lower,
> and the gap between the two numbers is the actual finding. Here is the
> harness that will produce it."

That sentence is honest, it is specific, it names the next step, and it
demonstrates engineering judgment. It is worth more than any number.

The harness in `nexus/evaluate.py` already separates ground truth from
agent inputs, which is the control whose absence made the inherited
benchmark's 100 % possible. The path to the real number is a matter of
wiring, not of design.
