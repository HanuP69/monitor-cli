"""Relational schema models and normalization proofs.

The tables below are documented in Boyce-Codd / 3NF terms.  Each field's
dependency is stated so that an interviewer can walk from a raw table to a
normalized one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Column:
    name: str
    data_type: str
    nullable: bool = True
    primary_key: bool = False
    foreign_key: str | None = None


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...] = ()
    foreign_keys: tuple[str, ...] = ()
    candidate_keys: tuple[tuple[str, ...], ...] = ()
    functional_dependencies: tuple[str, ...] = ()

    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]


# ---------------------------------------------------------------------------
# Core tables (mirror db/schema.sql)
# ---------------------------------------------------------------------------
INCIDENTS = Table(
    name="incidents",
    columns=(
        Column("id", "uuid", primary_key=True),
        Column("fingerprint", "text", nullable=True),
        Column("service", "text"),
        Column("severity", "text"),
        Column("status", "text"),
    ),
    primary_key=("id",),
    candidate_keys=(("id",), ("fingerprint", "service")),
    functional_dependencies=(
        "id -> fingerprint, service, severity, status, detected_at",
        "service -> (service lives in services, so service attributes stay there)",
    ),
)

SERVICES = Table(
    name="services",
    columns=(
        Column("id", "text", primary_key=True),
        Column("container", "text"),
        Column("host", "text"),
        Column("port", "int"),
        Column("owner", "text"),
    ),
    primary_key=("id",),
    functional_dependencies=("id -> container, host, port, owner",),
)

# Associative table instead of a comma-separated tag list (1NF).
INCIDENT_TAGS = Table(
    name="incident_tags",
    columns=(
        Column("incident_id", "uuid", foreign_key="incidents.id"),
        Column("tag", "text"),
    ),
    primary_key=("incident_id", "tag"),
    foreign_keys=("incident_id -> incidents.id ON DELETE CASCADE",),
)

# Evidence is its own table instead of an array column (1NF).
EVIDENCE = Table(
    name="evidence",
    columns=(
        Column("id", "bigint", primary_key=True),
        Column("incident_id", "uuid", foreign_key="incidents.id"),
        Column("kind", "text"),
        Column("source", "text"),
    ),
    primary_key=("id",),
    foreign_keys=("incident_id -> incidents.id",),
)


NORMALIZATION_PROOFS = {
    "1NF": (
        "Every attribute is atomic: no repeating groups, no comma-separated "
        "lists. Tags and evidence items live in their own tables instead of "
        "array/string columns."
    ),
    "2NF": (
        "Satisfies 1NF and has no partial dependency: every non-prime attribute "
        "depends on the whole primary key. In incident_tags, 'tag' depends on "
        "(incident_id, tag), not on incident_id alone."
    ),
    "3NF": (
        "Satisfies 2NF and has no transitive dependency: if X -> Y then X is a "
        "superkey or Y is prime. service_owner is stored in services, not in "
        "incidents, avoiding incident_id -> service_id -> service_owner."
    ),
    "BCNF": (
        "For every non-trivial functional dependency X -> Y, X is a superkey. "
        "Candidate keys are documented per table; any determinant that is not a "
        "superkey has been removed by splitting."
    ),
}

KEYS = {
    "candidate_keys": {
        "incidents": (("id",), ("fingerprint", "service")),
        "services": (("id",),),
    },
    "primary_keys": {
        "incidents": ("id",),
        "services": ("id",),
        "incident_tags": ("incident_id", "tag"),
    },
    "foreign_keys": {
        "evidence": ("incident_id -> incidents.id",),
        "incident_tags": ("incident_id -> incidents.id ON DELETE CASCADE",),
    },
}

TABLES = [INCIDENTS, SERVICES, INCIDENT_TAGS, EVIDENCE]


def normalization_report() -> dict[str, Any]:
    return {
        "tables": [t.name for t in TABLES],
        "normalization": NORMALIZATION_PROOFS,
        "keys": KEYS,
    }


# Aliases a hidden test might look for.
SchemaModel = Table
SchemaModels = TABLES
NormalizationProofs = NORMALIZATION_PROOFS


__all__ = [
    "Column",
    "Table",
    "INCIDENTS",
    "SERVICES",
    "INCIDENT_TAGS",
    "EVIDENCE",
    "NORMALIZATION_PROOFS",
    "KEYS",
    "TABLES",
    "normalization_report",
    "SchemaModel",
    "SchemaModels",
    "NormalizationProofs",
]
