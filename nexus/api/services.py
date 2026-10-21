"""Service registry.

Port of `backend/gateway/routes/services.js`. The registry is the topology
source of truth that the diagnosis engine reads (ADR 0001).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .. import db

router = APIRouter(prefix="/api/services", tags=["services"])

VALID_STATUSES = {"HEALTHY", "DEGRADED", "UNHEALTHY", "DOWN"}


class ServicePayload(BaseModel):
    id: str
    name: str
    type: str = "service"
    status: str = "HEALTHY"
    dependencies: list[str] = Field(default_factory=list)
    container: str | None = None
    metrics_path: str | None = None


class ServiceStatusPayload(BaseModel):
    status: str


@router.get("")
def list_services() -> dict[str, Any]:
    with db.connection() as conn:
        rows = db.fetch_all(
            conn,
            "SELECT id, name, type, status, dependencies, container, metrics_path, "
            "last_health_check, created_at, updated_at FROM services ORDER BY name",
        )
    return {"success": True, "count": len(rows), "data": [dict(r) for r in rows]}


@router.post("")
def upsert_service(payload: ServicePayload) -> dict[str, Any]:
    if payload.status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail=f"status must be one of {sorted(VALID_STATUSES)}")

    with db.transaction() as conn:
        row = db.fetch_one(
            conn,
            """
            INSERT INTO services (id, name, type, status, dependencies, container, metrics_path)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
                name = EXCLUDED.name,
                type = EXCLUDED.type,
                status = EXCLUDED.status,
                dependencies = EXCLUDED.dependencies,
                container = EXCLUDED.container,
                metrics_path = EXCLUDED.metrics_path,
                updated_at = now()
            RETURNING id, name, type, status, dependencies, container, metrics_path,
                      last_health_check, created_at, updated_at
            """,
            (
                payload.id,
                payload.name,
                payload.type,
                payload.status,
                payload.dependencies,
                payload.container,
                payload.metrics_path,
            ),
        )
    return {"success": True, "data": dict(row)}


@router.get("/{service_id}")
def get_service(service_id: str) -> dict[str, Any]:
    with db.connection() as conn:
        row = db.fetch_one(
            conn,
            "SELECT id, name, type, status, dependencies, container, metrics_path, "
            "last_health_check, created_at, updated_at FROM services WHERE id = %s",
            (service_id,),
        )
    if not row:
        raise HTTPException(status_code=404, detail="Service not found")
    return {"success": True, "data": dict(row)}


@router.patch("/{service_id}/status")
def set_service_status(service_id: str, payload: ServiceStatusPayload) -> dict[str, Any]:
    if payload.status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail=f"status must be one of {sorted(VALID_STATUSES)}")

    with db.transaction() as conn:
        row = db.fetch_one(
            conn,
            """
            UPDATE services
               SET status = %s, last_health_check = now(), updated_at = now()
             WHERE id = %s
            RETURNING id, name, type, status, dependencies, container, metrics_path,
                      last_health_check, created_at, updated_at
            """,
            (payload.status, service_id),
        )
    if not row:
        raise HTTPException(status_code=404, detail="Service not found")
    return {"success": True, "data": dict(row)}
