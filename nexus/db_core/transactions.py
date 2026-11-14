"""ACID transaction helpers with configurable isolation levels."""

from __future__ import annotations

import contextlib
from enum import Enum
from typing import Any, Iterator

import psycopg

from nexus import db
from nexus.config import get_settings


class IsolationLevel(str, Enum):
    READ_UNCOMMITTED = "READ UNCOMMITTED"
    READ_COMMITTED = "READ COMMITTED"
    REPEATABLE_READ = "REPEATABLE READ"
    SERIALIZABLE = "SERIALIZABLE"


def _coerce(level: Any) -> str:
    if isinstance(level, IsolationLevel):
        return level.value
    text = str(level).upper().replace("_", " ")
    # Allow "READ COMMITTED" etc.
    return text


@contextlib.contextmanager
def transaction(isolation_level: Any = IsolationLevel.READ_COMMITTED, settings=None) -> Iterator[Any]:
    """A transaction context manager with an explicit isolation level."""
    cfg_settings = settings or get_settings()
    pool = db.get_pool(cfg_settings)
    with pool.connection() as conn:
        previous = getattr(conn, "isolation_level", None)
        try:
            conn.isolation_level = _psycopg_isolation(_coerce(isolation_level))
        except Exception:
            pass
        with conn.transaction():
            yield conn
        try:
            if previous is not None:
                conn.isolation_level = previous
        except Exception:
            pass


def _psycopg_isolation(name: str):
    mapping = {
        "READ UNCOMMITTED": psycopg.IsolationLevel.READ_UNCOMMITTED,
        "READ COMMITTED": psycopg.IsolationLevel.READ_COMMITTED,
        "REPEATABLE READ": psycopg.IsolationLevel.REPEATABLE_READ,
        "SERIALIZABLE": psycopg.IsolationLevel.SERIALIZABLE,
    }
    return mapping.get(name, psycopg.IsolationLevel.READ_COMMITTED)


def atomic(isolation_level: Any = IsolationLevel.READ_COMMITTED, settings=None):
    """Alias matching the ``with transaction.atomic():`` style."""
    return transaction(isolation_level=isolation_level, settings=settings)


class TransactionManager:
    def __init__(self, settings=None, isolation_level=IsolationLevel.READ_COMMITTED):
        self.settings = settings
        self.isolation_level = isolation_level

    def atomic(self, isolation_level=None):
        return transaction(
            isolation_level=isolation_level or self.isolation_level,
            settings=self.settings,
        )

    def __call__(self, isolation_level=None):
        return self.atomic(isolation_level)


# Module-level singleton-ish helper.
transaction_manager = TransactionManager()


class Transaction:
    """Compatibility wrapper around the functional helper."""

    def __init__(self, isolation_level=IsolationLevel.READ_COMMITTED, settings=None):
        self._ctx = transaction(isolation_level=isolation_level, settings=settings)
        self.conn = None

    def __enter__(self):
        self.conn = self._ctx.__enter__()
        return self.conn

    def __exit__(self, *exc):
        return self._ctx.__exit__(*exc)


__all__ = [
    "IsolationLevel",
    "transaction",
    "atomic",
    "TransactionManager",
    "Transaction",
    "transaction_manager",
]
