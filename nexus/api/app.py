"""HTTP surface for NEXUS.

This is a direct port of the Node/Express gateway (ADR 0010). The response
envelope (`{"success": true, ...}` / `{"success": false, "error": ...}`) and
the endpoint paths are preserved exactly, because the Typer CLI is being
ported against the same contract and the characterisation tests
(`tests/test_cli_surface.py`) assert the surface.

What changed is what is behind it: MongoDB is gone, and the incident write
now commits the incident and its pending event in one transaction
(ADR 0003).
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from decimal import Decimal

from fastapi import FastAPI, Request
from fastapi.encoders import ENCODERS_BY_TYPE
from fastapi.responses import JSONResponse

from . import actions, admin, auth, incidents, services, telemetry

log = logging.getLogger(__name__)

# PostgreSQL NUMERIC arrives as `Decimal`, and the default encoder renders
# it as a *string* ("25.4"). That is wrong for an API: a latency in
# milliseconds is a number, and a client that has to parse it as a string
# to do arithmetic is a client that will get it wrong.
ENCODERS_BY_TYPE[Decimal] = float


def create_app(*, migrate_on_startup: bool = False) -> FastAPI:
    """Build the FastAPI application."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from .. import db

        if migrate_on_startup:
            db.migrate()
        db.get_pool()
        try:
            yield
        finally:
            db.close_pool()

    app = FastAPI(
        title="NEXUS",
        description="Incident intelligence and SRE triage API",
        version="0.2.0",
        lifespan=lifespan,
    )

    app.include_router(auth.router)
    app.include_router(services.router)
    app.include_router(incidents.router)
    app.include_router(admin.router)
    app.include_router(telemetry.router)
    app.include_router(actions.router)

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):  # pragma: no cover
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": "Internal Server Error"},
        )

    return app


app = create_app()
