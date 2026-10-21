"""nexus_core — the pure part of NEXUS.

This package holds everything that must be evaluable without
infrastructure: the statistical machinery the detector uses, the time-series
representation, and — from Phase 5 — the diagnosis engine itself.

**The constraint is structural, not aspirational.** This package may import
only from the Python standard library, numpy and scipy. It must not import
`psycopg`, `redis`, `fastapi`, `langgraph`, `httpx`, `torch` or any LLM
client. `tests/test_core_purity.py` walks the AST of every module here and
fails the build if that constraint is broken.

Why it matters:

* A calibration study over thousands of labelled scenarios must run in CI in
  seconds, with no Docker.
* The engine must be reproducible: the same evidence must always yield the
  same posterior.
* The engine must be inspectable: `nexus diagnosis explain` re-derives the
  result locally and shows the reasoning, so the operator is not looking at
  a stored number from an opaque process.
* The statistics must have **one** implementation. The baseline had three
  divergent z-scores, which is how a monitoring system ends up unable to
  reproduce its own incidents.

## Modules

| Module | Purpose |
| --- | --- |
| `stats` | Robust baselines (median + MAD), EWMA, change-point detection, the canonical z-score |
| `series` | Bucketed metric series — the durable representation of a metric history |
| `anomaly` | Combining the statistics into a single verdict |
| `diagnosis` | Evidence to a ranked hypothesis. *Becomes a calibrated posterior in Phase 5* (ADR 0006) |
"""

__all__ = ["__version__", "stats", "series", "anomaly"]

__version__ = "0.2.0"
