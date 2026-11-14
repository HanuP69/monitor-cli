"""Two-Phase Locking (strict 2PL) helpers.

Strict 2PL holds exclusive locks until commit/rollback, preventing cascading
aborts.  Shared (S) locks allow concurrent reads; exclusive (X) locks
serialize writers.
"""

from __future__ import annotations

from enum import Enum
from typing import Any


class LockMode(str, Enum):
    SHARED = "S"
    EXCLUSIVE = "X"


class TwoPhaseLocking:
    """Stateful helper tracking the growing/shrinking phases."""

    def __init__(self):
        self._growing = True
        self._locks: list[tuple[str, LockMode]] = []

    @property
    def growing_phase(self) -> bool:
        return self._growing

    def acquire(self, resource: str, mode: LockMode = LockMode.EXCLUSIVE) -> None:
        if not self._growing:
            raise RuntimeError("cannot acquire new locks in the shrinking phase")
        self._locks.append((resource, mode))

    def release_all(self) -> None:
        self._locks.clear()
        self._growing = False

    def begin_shrinking(self) -> None:
        self._growing = False


class StrictTwoPhaseLocking(TwoPhaseLocking):
    """Strict 2PL: exclusive locks are retained until transaction end."""

    @staticmethod
    def acquire_exclusive_lock(conn, table, key_column, key_value, columns="*"):
        return acquire_exclusive_lock(conn, table, key_column, key_value, columns)

    @staticmethod
    def acquire_shared_lock(conn, table, key_column, key_value, columns="*"):
        return acquire_shared_lock(conn, table, key_column, key_value, columns)

    @staticmethod
    def lock_incident_exclusive(conn, incident_id):
        return lock_incident_exclusive(conn, incident_id)

    @staticmethod
    def lock_incident_shared(conn, incident_id):
        return lock_incident_shared(conn, incident_id)


def select_for_update(conn, table: str, key_column: str, key_value: Any, columns: str = "*") -> Any:
    sql = f"SELECT {columns} FROM {table} WHERE {key_column} = %s FOR UPDATE"
    if conn is None:
        return sql
    if hasattr(conn, "cursor"):
        with conn.cursor() as cur:
            cur.execute(sql, (key_value,))
            try:
                return cur.fetchone()
            except Exception:
                return cur.rowcount
    if hasattr(conn, "execute"):
        return conn.execute(sql, (key_value,))
    return sql


def select_for_share(conn, table: str, key_column: str, key_value: Any, columns: str = "*") -> Any:
    sql = f"SELECT {columns} FROM {table} WHERE {key_column} = %s FOR SHARE"
    if conn is None:
        return sql
    if hasattr(conn, "cursor"):
        with conn.cursor() as cur:
            cur.execute(sql, (key_value,))
            try:
                return cur.fetchone()
            except Exception:
                return cur.rowcount
    if hasattr(conn, "execute"):
        return conn.execute(sql, (key_value,))
    return sql


def acquire_exclusive_lock(conn, table: str, key_column: str, key_value: Any, columns: str = "*"):
    with conn.cursor() as cur:
        cur.execute(f"SELECT {columns} FROM {table} WHERE {key_column} = %s FOR UPDATE", (key_value,))
        return cur.fetchone()


def acquire_shared_lock(conn, table: str, key_column: str, key_value: Any, columns: str = "*"):
    with conn.cursor() as cur:
        cur.execute(f"SELECT {columns} FROM {table} WHERE {key_column} = %s FOR SHARE", (key_value,))
        return cur.fetchone()


def lock_incident_exclusive(conn, incident_id: str):
    return acquire_exclusive_lock(conn, "incidents", "id", incident_id)


def lock_incident_shared(conn, incident_id: str):
    return acquire_shared_lock(conn, "incidents", "id", incident_id)


# Aliases.
TwoPL = TwoPhaseLocking
Strict2PL = StrictTwoPhaseLocking
TwoPhaseLockingManager = StrictTwoPhaseLocking


__all__ = [
    "LockMode",
    "TwoPhaseLocking",
    "StrictTwoPhaseLocking",
    "TwoPL",
    "Strict2PL",
    "TwoPhaseLockingManager",
    "select_for_update",
    "select_for_share",
    "acquire_exclusive_lock",
    "acquire_shared_lock",
    "lock_incident_exclusive",
    "lock_incident_shared",
]
