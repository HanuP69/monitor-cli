# NEXUS CLI Contract

**Status:** Frozen for Phase 1 implementation · 2026-10-22
**Rule:** This document is the specification. The implementation follows it, not
the other way round. Any deviation requires an amendment to this file in the
same commit.

## Design principles

1. **The CLI is the operator interface.** It is what an interviewer runs. It
   must be legible without reading the source.
2. **Every command is scriptable.** Flags for everything; JSON output
   available via `--json` for every read command, so the demo script and the
   benchmark harness can consume the same interface a human uses.
3. **No command silently depends on a process you did not start.** If a
   command needs a service, it says which and how to start it.
4. **Exit codes are meaningful.** `0` success, `1` operational failure,
   `2` usage error, `3` "the system could not decide" (abstention).

---

## Command surface

### `nexus up`
Bring up the local infrastructure and application services.

```
nexus up                # start postgres, redis, nexus-api, nexus-worker(s)
nexus up --detach       # same, but return once healthy
nexus up --down         # tear down
nexus up --status       # show component health
```

Starts: PostgreSQL (with the `pgvector` extension), Redis, the NEXUS API, and
one worker by default. Waits for health, then prints a component table.

### `nexus monitor start` / `nexus monitor stop` / `nexus monitor status`
Run the monitoring daemon. This is the probe loop: it scrapes `/metrics` from
every node in the topology, maintains robust baselines, detects anomalies, and
emits events into the ingest path.

```
nexus monitor start                 # foreground
nexus monitor start --detach        # background
nexus monitor status
nexus monitor stop
```

The daemon is a **separate process** from the operator CLI. The operator uses
one terminal; the daemon runs in another. Both must work concurrently.

### `nexus chaos`
Fault injection, driven by the catalogue in `chaos/catalog/`.

```
nexus chaos list                              # show every scenario + layer
nexus chaos inject <scenario-id>              # inject one fault
nexus chaos inject <scenario-id> --json       # machine-readable result
nexus chaos revert <scenario-id>              # undo
nexus chaos test worker-crash                 # run a named reliability scenario
nexus chaos test --suite reliability           # run the whole suite
```

`nexus chaos list` output includes, per scenario: id, layer, description,
target, and the expected root cause. The expected root cause is shown to the
operator because this is a test environment — hiding it would make the tool
useless for its actual purpose.

### `nexus incidents`
The incident ledger.

```
nexus incidents list
nexus incidents list --status DIAGNOSED --severity HIGH
nexus incidents list --json
nexus incidents show INC-1042
nexus incidents show INC-1042 --json
nexus incidents verify INC-1042
```

`show` renders the full dossier: status, severity, timeline, evidence with
provenance, the ranked candidate hypotheses with calibrated posteriors, the
trigger request and trace id if attribution succeeded, the propagation chain,
and any proposed action with its approval state.

`verify` re-runs the independent health check against the affected component
and reports whether the incident is genuinely recovered — as opposed to
merely having been marked resolved.

### `nexus diagnosis`
Explain the mathematical diagnosis.

```
nexus diagnosis explain INC-1042
nexus diagnosis explain INC-1042 --json
nexus diagnosis explain INC-1042 --evidence     # full evidence with log-likelihoods
nexus diagnosis compare --incident INC-1042 --baseline rule-based
```

`explain` must show, for the winning hypothesis:
- the prior used and where it came from
- each evidence item: source, timestamp, observed value, the model that
  consumed it, the log-likelihood it contributed, and the likelihood ratio
- how correlated evidence was combined (noisy-OR over a fault→symptom chain)
- the final posterior, the margin over the runner-up, and the calibration
  status
- whether the engine abstained, and if so why

This command is the primary artefact an interviewer will read. It must be
honest: if the engine is uncertain, it says so.

### `nexus knowledge`
Runbook and postmortem retrieval.

```
nexus knowledge search "database connection pool exhaustion"
nexus knowledge search "..." --top-k 5
nexus knowledge search "..." --json
nexus knowledge show <doc-id>
```

### `nexus actions`
Approve and inspect remediation.

```
nexus actions list
nexus actions show <action-id>
nexus actions approve <action-id>
nexus actions approve INC-1042          # approve the incident's pending action
nexus actions reject <action-id> --reason "..."
nexus actions execute <action-id>       # execute an approved action
```

Approval requires a recorded operator identity. Every approve/reject is an
append-only audit entry.

### `nexus evaluate`
Offline diagnosis evaluation.

```
nexus evaluate --dataset datasets/heldout/
nexus evaluate --dataset datasets/heldout/ --baseline rule-based
nexus evaluate --dataset datasets/heldout/ --metrics brier,ece,top1,top3,abstention
nexus evaluate --dataset datasets/heldout/ --bootstrap        # confidence intervals
nexus evaluate --dataset datasets/heldout/ --json
```

Reports: Top-1 accuracy, Top-3 recall, macro F1, Brier score, expected
calibration error, abstention rate and abstention quality, with confidence
intervals where the sample size warrants them. **The dataset name and its
provenance label (SYNTHETIC / EXTERNAL / HELD-OUT) are printed in the header.**
A dataset whose provenance is unknown must not be silently labelled.

### `nexus benchmark`
Reliability and performance.

```
nexus benchmark reliability
nexus benchmark reliability --scenario worker-crash-after-read
nexus benchmark load --workers 1,2,4
nexus benchmark load --workers 4 --duration 120
```

`reliability` reports: duplicate incident rate, lost-job count, recovery
success rate, mean time to detect / diagnose / recover.
`load` reports throughput and P50/P95 latency at each worker count — and
explicitly reports whether adding workers helped, rather than assuming it
did.

---

## Commands that exist today and must survive the port

These are the baseline commands (`cli/bin/nexus.js`). Each must be
reproduced in Typer, with equivalent behaviour, before the Node CLI is
deleted. The characterisation tests in `tests/test_cli_surface.py` and
`tests/test_cli_behaviour.py` enforce this.

| Baseline command | New command | Notes |
| --- | --- | --- |
| `nexus auth register <email> <pass> <name> --role` | `nexus auth register` | Same scrypt scheme |
| `nexus auth login` / `logout` / `whoami` | same | Redis session, 24 h sliding TTL |
| `nexus status` | `nexus status` | Health + topology table |
| `nexus incidents` | `nexus incidents list` | |
| `nexus triage <id>` | `nexus incidents show <id>` | |
| `nexus stress` | `nexus load` (or `nexus bench load`) | Concurrency + p50/p90/p99 + error breakdown |
| `nexus evaluate` | `nexus evaluate` | **Must additionally fix the dataset-name bug** (ADR: claim audit §1.3) |
| `nexus replay <file>` | `nexus replay <file>` | Ingests an external incident JSON |
| `nexus monitor` | `nexus monitor start` | Gains `--detach`/`--status`/`--stop` |

**Deletions are explicit and deliberate.** The baseline README documents
`nexus inject REDIS_OVERLOAD`; that command **never existed** in the baseline
binary. It is replaced by `nexus chaos inject <scenario-id>` with a real
catalogue behind it — not resurrected as a stub.

---

## Output conventions

- All read commands accept `--json` and emit a single JSON object on stdout,
  with diagnostics on stderr. This keeps the human output richly formatted
  while keeping the machine output clean.
- Every table is column-aligned and has a header.
- Numbers that are estimates are marked as such. Measurements carry their
  provenance. See `docs/claims-audit.md`.
- No command prints a dataset, model, or benchmark name that it did not
  actually load.
