"""The only module in NEXUS that talks to PostgreSQL.

Everything else goes through this one, so that the transactional boundaries
are visible in one place. In particular the outbox write lives here
(ADR 0003): an incident and its pending event are committed in a single
transaction, and there is no code path that writes one without the other.
"""

from __future__ import annotations

import logging
import re
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import Settings, get_settings

log = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"
SCHEMA_VERSION = "0001_initial"

_VECTOR_BLOCK = re.compile(
    r"-- \+nexus:vector-begin.*?-- \+nexus:vector-end",
    re.DOTALL,
)

_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()
_vector_state: bool | None = None


# ---------------------------------------------------------------------------
# Pool lifecycle
# ---------------------------------------------------------------------------

def get_pool(settings: Settings | None = None) -> ConnectionPool:
    """Return the process-wide connection pool, creating it on first use."""
    global _pool
    if _pool is not None:
        return _pool

    with _pool_lock:
        if _pool is None:
            cfg = settings or get_settings()
            _pool = ConnectionPool(
                conninfo=cfg.database_url,
                min_size=1,
                max_size=10,
                kwargs={"row_factory": dict_row},
                open=True,
                timeout=10.0,
            )
            log.info("postgres pool ready")
    return _pool


def close_pool() -> None:
    """Close the pool. Safe to call when no pool was ever opened."""
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None
            log.info("postgres pool closed")


@contextmanager
def connection() -> Iterator[psycopg.Connection]:
    """Borrow a connection from the pool."""
    with get_pool().connection() as conn:
        yield conn


@contextmanager
def transaction() -> Iterator[psycopg.Connection]:
    """Run a block inside a single transaction.

    The transaction commits when the block exits normally and rolls back if
    it raises. This is the boundary used for the outbox write: the incident
    row and the pending-event row are inserted inside one of these.
    """
    with get_pool().connection() as conn:
        with conn.transaction():
            yield conn


# ---------------------------------------------------------------------------
# Query helpers
# ---------------------------------------------------------------------------

def fetch_one(conn: psycopg.Connection, sql: str, params: Sequence[Any] | dict | None = None) -> dict | None:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def fetch_all(conn: psycopg.Connection, sql: str, params: Sequence[Any] | dict | None = None) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def execute(conn: psycopg.Connection, sql: str, params: Sequence[Any] | dict | None = None) -> int:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.rowcount


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------

def vector_available(conn: psycopg.Connection) -> bool:
    """Whether pgvector is usable in this database.

    When it is not, the deployment still works: full-text retrieval remains
    available and semantic retrieval is degraded. That is the architectural
    principle from the README, and it is enforced here rather than asserted.
    """
    global _vector_state
    if _vector_state is not None:
        return _vector_state

    row = fetch_one(
        conn,
        "SELECT 1 AS ok FROM pg_available_extensions WHERE name = 'vector'",
    )
    if row is None:
        _vector_state = False
        return False

    try:
        execute(conn, "CREATE EXTENSION IF NOT EXISTS vector")
        _vector_state = True
    except psycopg.Error as exc:  # pragma: no cover - depends on server build
        log.warning("pgvector present but could not be enabled: %s", exc)
        _vector_state = False
    return _vector_state


def render_schema(conn: psycopg.Connection) -> tuple[str, bool]:
    """Return the schema SQL to apply, and whether pgvector is in play."""
    raw = SCHEMA_PATH.read_text(encoding="utf-8")
    if vector_available(conn):
        return raw, True
    return _VECTOR_BLOCK.sub("-- pgvector unavailable: vector objects skipped.", raw), False


def migrate(settings: Settings | None = None) -> dict:
    """Apply the schema. Idempotent."""
    cfg = settings or get_settings()
    with get_pool(cfg).connection() as conn:
        with conn.transaction():
            has_vector = vector_available(conn)
            sql, _ = render_schema(conn)
            conn.execute(sql)

            execute(
                conn,
                """
                INSERT INTO schema_migrations (version) VALUES (%s)
                ON CONFLICT (version) DO NOTHING
                """,
                (SCHEMA_VERSION,),
            )

    log.info("schema applied (pgvector=%s)", has_vector)
    return {"version": SCHEMA_VERSION, "pgvector": has_vector}


def applied_migrations(conn: psycopg.Connection) -> list[str]:
    rows = fetch_all(conn, "SELECT version FROM schema_migrations ORDER BY version")
    return [r["version"] for r in rows]


def health(conn: psycopg.Connection) -> dict:
    """Database health for the `/health` endpoint."""
    try:
        row = fetch_one(conn, "SELECT 1 AS ok")
        return {
            "state": "UP" if row else "DEGRADED",
            "pgvector": vector_available(conn),
        }
    except psycopg.Error as exc:
        return {"state": "DOWN", "error": str(exc)}
