"""The only module in NEXUS that talks to PostgreSQL.

Everything else goes through this one, so that the transactional boundaries
are visible in one place. In particular the outbox write lives here
(ADR 0003): an incident and its pending event are committed in a single
transaction, and there is no code path that writes one without the other.
"""

from __future__ import annotations

import logging
import os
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

REPO_ROOT = Path(__file__).resolve().parent.parent


def _schema_dir() -> Path:
    """Locate the directory holding `schema.sql` and `migrations/`.

    The schema lives at the repository root in `db/`, but the package is
    also installed into site-packages, where that path does not exist. The
    search order is therefore:

      1. ``NEXUS_SCHEMA_DIR`` — explicit override.
      2. ``<repo root>/db`` — the development layout.
      3. ``<package>/data`` — package data, when it is shipped that way.
      4. ``<cwd>/db`` — the container layout, where WORKDIR is the repo root.
    """
    candidates: list[Path] = []

    override = os.environ.get("NEXUS_SCHEMA_DIR")
    if override:
        candidates.append(Path(override))

    candidates.append(REPO_ROOT / "db")
    candidates.append(Path(__file__).resolve().parent / "data")
    candidates.append(Path.cwd() / "db")

    for candidate in candidates:
        if (candidate / "schema.sql").exists():
            return candidate

    raise FileNotFoundError(
        "could not locate schema.sql; looked in "
        + ", ".join(str(c) for c in candidates)
        + ". Set NEXUS_SCHEMA_DIR to the directory that holds it."
    )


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


def reset_pool() -> None:
    """Discard the pool and open a fresh one.

    Needed after the database has been restarted: the pool's connections
    point at a server that no longer exists, and `psycopg_pool` will spend
    its reconnect timeout waiting for them instead of opening new ones.
    """
    close_pool()
    get_pool()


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
    raw = (_schema_dir() / "schema.sql").read_text(encoding="utf-8")
    if vector_available(conn):
        return raw, True
    return _VECTOR_BLOCK.sub("-- pgvector unavailable: vector objects skipped.", raw), False


# A fixed advisory-lock key. Two migrators running at once would otherwise
# race on `CREATE TABLE IF NOT EXISTS` and one would fail with a duplicate
# pg_type error. The lock makes concurrent migration safe, which matters
# because both the CLI (`nexus up`) and the API container migrate on start.
MIGRATION_LOCK_KEY = 0x4E455855  # "NEXU"


def migrate(settings: Settings | None = None) -> dict:
    """Apply the schema and any pending migrations. Idempotent.

    The base schema is re-applied every time (it is written with
    `IF NOT EXISTS` throughout), and the ordered migrations in
    `db/migrations/` are applied once each, tracked in
    `schema_migrations`.
    """
    cfg = settings or get_settings()
    applied: list[str] = []

    with get_pool(cfg).connection() as conn:
        # Serialise against any other migrator.
        conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_KEY,))
        try:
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
                applied.append(SCHEMA_VERSION)

                already = {row["version"] for row in
                           fetch_all(conn, "SELECT version FROM schema_migrations")}
                migrations_dir = _schema_dir() / "migrations"
                for path in sorted(migrations_dir.glob("*.sql")):
                    version = path.stem
                    if version in already:
                        continue
                    conn.execute(path.read_text(encoding="utf-8"))
                    execute(
                        conn,
                        "INSERT INTO schema_migrations (version) VALUES (%s) "
                        "ON CONFLICT (version) DO NOTHING",
                        (version,),
                    )
                    applied.append(version)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_KEY,))

    log.info("schema applied (pgvector=%s, migrations=%s)", has_vector, applied)
    return {"version": SCHEMA_VERSION, "pgvector": has_vector, "migrations": applied}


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
