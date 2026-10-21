"""NEXUS application package.

Layering rules (ADR 0001, 0004, 0006):

    nexus_core   pure Python. No database, no Redis, no HTTP, no LLM.
    nexus.db     the only module that talks to PostgreSQL.
    nexus.bus    the only module that talks to Redis.
    nexus.api    HTTP surface (FastAPI).
    nexus.worker Redis Streams consumer (LangGraph).
    nexus.cli    operator interface (Typer).

The dependency direction is strictly downward. `nexus_core` in particular must
never import from `nexus` — `tests/test_core_purity.py` enforces it.
"""

__version__ = "0.2.0"
