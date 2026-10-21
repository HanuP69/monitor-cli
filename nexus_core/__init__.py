"""nexus_core — the pure part of NEXUS.

This package holds the diagnosis engine and any other logic that must be
evaluable without infrastructure. It is the direct answer to the requirement
that the engine be testable, calibratable and reproducible.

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

The diagnosis engine itself arrives in Phase 5 (ADR 0006). What exists now
is the package boundary and the enforcement.
"""

__all__ = ["__version__"]

__version__ = "0.2.0"
