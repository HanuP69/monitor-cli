"""Health and administrative endpoints.

Port of `backend/gateway/routes/admin.js`.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter

from .. import bus, db

router = APIRouter(prefix="/api", tags=["admin"])

STARTED_AT = time.time()

DEFAULT_SERVICES = [
    {"id": "gateway", "name": "API Gateway", "type": "service", "dependencies": ["order-service"]},
    {"id": "order-service", "name": "Order Service", "type": "service",
     "dependencies": ["payment-service", "inventory-service"]},
    {"id": "payment-service", "name": "Payment Service", "type": "service",
     "dependencies": ["redis", "postgres"]},
    {"id": "inventory-service", "name": "Inventory Service", "type": "service",
     "dependencies": ["postgres"]},
    {"id": "redis", "name": "Redis Cache & Lock Cluster", "type": "cache", "dependencies": []},
    {"id": "postgres", "name": "PostgreSQL Primary Database", "type": "database", "dependencies": []},
]


@router.get("/health")
def health() -> dict[str, Any]:
    """Component health.

    `database.state` is kept numerically compatible with the baseline's
    mongoose `readyState` (1 == connected) so the CLI's health rendering does
    not need to change shape.
    """
    with db.connection() as conn:
        db_state = db.health(conn)

    connected = db_state.get("state") == "UP"
    redis_state = bus.health()

    overall = "UP" if connected and redis_state.get("state") == "UP" else "DEGRADED"
    return {
        "status": overall,
        "timestamp": time.time(),
        "uptime": int(time.time() - STARTED_AT),
        "database": {
            "state": 1 if connected else 0,
            "connected": connected,
            "pgvector": bool(db_state.get("pgvector")),
            "error": db_state.get("error"),
        },
        "redis": redis_state,
    }


@router.post("/admin/seed")
def seed() -> dict[str, Any]:
    """Seed the service registry with the default topology."""
    with db.transaction() as conn:
        for service in DEFAULT_SERVICES:
            db.execute(
                conn,
                """
                INSERT INTO services (id, name, type, status, dependencies, last_health_check)
                VALUES (%s, %s, %s, 'HEALTHY', %s, now())
                ON CONFLICT (id) DO UPDATE SET
                    name = EXCLUDED.name,
                    type = EXCLUDED.type,
                    dependencies = EXCLUDED.dependencies,
                    updated_at = now()
                """,
                (service["id"], service["name"], service["type"], service["dependencies"]),
            )
    return {"success": True, "message": "Default services seeded successfully"}


@router.get("/admin/stats")
def stats() -> dict[str, Any]:
    """Aggregate counts for the operator dashboard."""
    with db.connection() as conn:
        row = db.fetch_one(
            conn,
            """
            SELECT
                (SELECT count(*) FROM services)                              AS total_services,
                (SELECT count(*) FROM incidents WHERE status NOT IN ('RESOLVED','CLOSED'))
                                                                            AS active_incidents,
                (SELECT count(*) FROM incidents WHERE status IN ('RESOLVED','CLOSED'))
                                                                            AS resolved_incidents,
                (SELECT count(*) FROM outbox)                               AS total_events,
                (SELECT count(*) FROM dead_letters)                         AS dead_letters,
                (SELECT count(*) FROM actions)                               AS total_actions,
                (SELECT count(*) FROM diagnoses)                             AS total_diagnoses
            """,
        )
    return {"success": True, "data": dict(row)}
