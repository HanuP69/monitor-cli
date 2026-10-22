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
    {"id": "gateway", "name": "API Gateway (NGINX)", "type": "service",
     "dependencies": ["order-service"], "container": "nexus-nginx"},
    {"id": "order-service", "name": "Order Service", "type": "service",
     "dependencies": ["payment-service", "inventory-service"],
     "container": "nexus-order-service"},
    {"id": "payment-service", "name": "Payment Service", "type": "service",
     "dependencies": ["redis", "postgres"], "container": "nexus-payment-service"},
    {"id": "inventory-service", "name": "Inventory Service", "type": "service",
     "dependencies": ["postgres"], "container": "nexus-inventory-service"},
    {"id": "redis", "name": "Redis Cache & Lock Cluster", "type": "cache",
     "dependencies": [], "container": "nexus-redis"},
    {"id": "postgres", "name": "PostgreSQL Primary Database", "type": "database",
     "dependencies": [], "container": "nexus-postgres"},
]

# The version the fixtures are running, and the one a rollback would return
# to. The rollback action is refused when there is no previous version
# recorded — there is no deployment history to roll back to, and pretending
# otherwise would be worse than refusing.
SERVICE_VERSIONS = {
    "gateway": ("2.0.0", "1.9.0"),
    "order-service": ("2.0.0", "1.9.0"),
    "payment-service": ("2.0.0", "1.9.0"),
    "inventory-service": ("2.0.0", "1.9.0"),
    "redis": ("7-alpine", None),
    "postgres": ("pg16", None),
}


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


# Where each service can be reached **from inside the compose network**.
#
# These are the in-network addresses, not the published host ports: the
# verifier and the executor both run inside the API container, where
# `127.0.0.1` is the container itself. The *host* addresses live in
# `nexus.config.json`, which is what the monitoring daemon scrapes.
SERVICE_ENDPOINTS = {
    "gateway": ("nginx", 80, "/metrics"),
    "order-service": ("order-service", 3001, "/metrics"),
    "payment-service": ("payment-service", 3002, "/metrics"),
    "inventory-service": ("inventory-service", 3003, "/metrics"),
    "redis": ("redis", 6379, None),
    "postgres": ("postgres", 5432, None),
}

# The published address, which is what a tool running on the host uses.
SERVICE_PUBLIC_ENDPOINTS = {
    "gateway": ("127.0.0.1", 8080),
    "order-service": ("127.0.0.1", 3001),
    "payment-service": ("127.0.0.1", 3002),
    "inventory-service": ("127.0.0.1", 3003),
    "redis": ("127.0.0.1", 6380),
    "postgres": ("127.0.0.1", 5434),
}


@router.post("/admin/seed")
def seed() -> dict[str, Any]:
    """Seed the service registry with the default topology."""
    with db.transaction() as conn:
        for service in DEFAULT_SERVICES:
            db.execute(
                conn,
                """
                INSERT INTO services
                    (id, name, type, status, dependencies, container, version,
                     previous_version, host, port, public_host, public_port,
                     metrics_path, last_health_check)
                VALUES (%s, %s, %s, 'HEALTHY', %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (id) DO UPDATE SET
                    name = EXCLUDED.name,
                    type = EXCLUDED.type,
                    dependencies = EXCLUDED.dependencies,
                    container = EXCLUDED.container,
                    version = COALESCE(EXCLUDED.version, services.version),
                    previous_version = COALESCE(EXCLUDED.previous_version, services.previous_version),
                    host = EXCLUDED.host,
                    port = EXCLUDED.port,
                    public_host = EXCLUDED.public_host,
                    public_port = EXCLUDED.public_port,
                    metrics_path = EXCLUDED.metrics_path,
                    updated_at = now()
                """,
                (
                    service["id"],
                    service["name"],
                    service["type"],
                    service["dependencies"],
                    service.get("container"),
                    SERVICE_VERSIONS.get(service["id"], (None, None))[0],
                    SERVICE_VERSIONS.get(service["id"], (None, None))[1],
                    # In-network address: used by the executor, the verifier
                    # and the monitor, which all run inside the compose
                    # network.
                    SERVICE_ENDPOINTS.get(service["id"], ("127.0.0.1", None, "/metrics"))[0],
                    SERVICE_ENDPOINTS.get(service["id"], ("127.0.0.1", None, "/metrics"))[1],
                    # Published address: used by the fault injector and the
                    # operator's CLI, which run on the host.
                    SERVICE_PUBLIC_ENDPOINTS.get(service["id"], ("127.0.0.1", None))[0],
                    SERVICE_PUBLIC_ENDPOINTS.get(service["id"], ("127.0.0.1", None))[1],
                    SERVICE_ENDPOINTS.get(service["id"], ("127.0.0.1", None, "/metrics"))[2],
                ),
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
