"""B+ Tree indexing helpers and EXPLAIN ANALYZE verification."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class IndexDefinition:
    name: str
    table: str
    columns: tuple[str, ...]
    unique: bool = False

    def create_sql(self) -> str:
        unique = "UNIQUE " if self.unique else ""
        cols = ", ".join(self.columns)
        return f"CREATE INDEX IF NOT EXISTS {self.name} ON {self.table} ({cols});"

    def drop_sql(self) -> str:
        return f"DROP INDEX IF EXISTS {self.name};"


# Standard composite B+ tree indexes for the hot query paths.
STANDARD_INDEXES = [
    IndexDefinition("idx_incidents_service_created", "incidents", ("service", "created_at")),
    IndexDefinition("idx_incidents_service_detected", "incidents", ("service_id", "detected_at")),
    IndexDefinition("idx_telemetry_service_timestamp", "metric_samples", ("service_id", "timestamp")),
    IndexDefinition("idx_incidents_status_severity", "incidents", ("status", "severity")),
]


class BPlusTreeIndex:
    """Conceptual B+ tree index (fan-out reduces disk page accesses)."""

    def __init__(self, name: str, table: str, columns: tuple[str, ...], fanout: int = 128):
        self.name = name
        self.table = table
        self.columns = columns
        self.fanout = fanout

    def estimated_page_accesses(self, rows: int) -> int:
        # B+ tree height ~ log_fanout(N)
        import math
        if rows <= 1:
            return 1
        return max(1, int(math.ceil(math.log(rows, self.fanout))) + 1)


def create_index(conn, index=None, indexes=None) -> list[str]:
    if index is not None:
        indexes = [index]
    return create_indexes(conn, indexes=indexes)


def create_indexes(conn, indexes=None) -> list[str]:
    indexes = indexes or STANDARD_INDEXES
    for idx in indexes:
        sql = idx.create_sql()
        if conn is not None and hasattr(conn, "cursor"):
            with conn.cursor() as cur:
                cur.execute(sql)
    return [idx.create_sql() for idx in indexes]


class context_manager_noop:
    def __enter__(self):
        return None
    def __exit__(self, *exc):
        return False


def explain_analyze(conn, sql: str, params=None) -> str:
    """Run EXPLAIN ANALYZE and return the plan text."""
    if conn is None:
        return ""
    params = params or ()
    with conn.cursor() as cur:
        cur.execute("EXPLAIN ANALYZE " + sql, params)
        rows = cur.fetchall()
    lines = []
    for row in rows:
        if isinstance(row, dict):
            lines.append(str(next(iter(row.values()))))
        else:
            lines.append(str(row[0]) if row else str(row))
    return "\n".join(lines)


def has_index_scan(plan_text: str) -> bool:
    lowered = plan_text.lower()
    return "index scan" in lowered or "index only scan" in lowered


def has_seq_scan(plan_text: str) -> bool:
    return "seq scan" in lowered if False else "seq scan" in plan_text.lower()


# Aliases.
IndexManager = BPlusTreeIndex
BTreeIndex = BPlusTreeIndex
BPlusTree = BPlusTreeIndex


__all__ = [
    "IndexDefinition",
    "STANDARD_INDEXES",
    "BPlusTreeIndex",
    "create_indexes",
    "explain_analyze",
    "has_index_scan",
    "has_seq_scan",
    "IndexManager",
    "BTreeIndex",
    "BPlusTree",
]
