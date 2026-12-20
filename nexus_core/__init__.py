"""nexus_core — the pure part of NEXUS.

This package contains the detector statistics, diagnosis engines and calibration tools.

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
* Each diagnosis records how evidence contributed to its ranking.
* The statistics must have **one** implementation. The baseline had three
  divergent z-scores, which is how a monitoring system ends up unable to
  reproduce its own incidents.

## Modules

| Module | Purpose |
| --- | --- |
| `stats` | Robust baselines (median + MAD), EWMA, change-point detection, the canonical z-score |
| `anomaly` | Combining the statistics into a single verdict |
| `engine` | Bayesian diagnosis with topology and abstention |
| `diagnosis` | Legacy comparison engine |

"""

__all__ = ["__version__", "stats", "anomaly", "engine", "diagnosis"]

__version__ = "0.2.0"
