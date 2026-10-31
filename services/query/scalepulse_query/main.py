import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from scalepulse_query.projector import apply_feed_page, current_checkpoint

logger = logging.getLogger(__name__)


async def project_forever(engine: AsyncEngine, ingest_url: str, ingest_token: str) -> None:
    headers = {"Authorization": f"Bearer {ingest_token}"}
    async with httpx.AsyncClient(timeout=5) as client:
        while True:
            try:
                after = await current_checkpoint(engine)
                response = await client.get(
                    f"{ingest_url.rstrip('/')}/internal/v1/events",
                    params={"after_position": after, "limit": 500},
                    headers=headers,
                )
                response.raise_for_status()
                events = response.json()["events"]
                if events:
                    await apply_feed_page(engine, events)
            except asyncio.CancelledError:
                raise
            except (httpx.HTTPError, SQLAlchemyError, ValueError, KeyError) as error:
                logger.warning("query projector iteration failed (%s)", type(error).__name__)
            await asyncio.sleep(0.5)


def create_app(
    database_url: str | None = None,
    ingest_url: str | None = None,
    ingest_token: str | None = None,
) -> FastAPI:
    database_url = database_url or os.environ.get("SCALEPULSE_DATABASE_URL")
    ingest_url = ingest_url or os.environ.get("SCALEPULSE_INGEST_URL")
    ingest_token = (
        ingest_token if ingest_token is not None else os.environ.get("SCALEPULSE_INGEST_TOKEN")
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine: AsyncEngine | None = (
            create_async_engine(database_url, pool_pre_ping=True) if database_url else None
        )
        app.state.database_engine = engine
        task = None
        if engine is not None and ingest_url and ingest_token:
            task = asyncio.create_task(project_forever(engine, ingest_url, ingest_token))
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            if engine is not None:
                await engine.dispose()

    app = FastAPI(title="ScalePulse Analytics Query", version="0.1.0", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "healthy", "service": "ScalePulse Analytics Query"}

    @app.get("/ready")
    async def ready() -> dict[str, str]:
        engine = app.state.database_engine
        if engine is None:
            raise HTTPException(status_code=503, detail="database_not_configured")
        async with engine.connect() as connection:
            await connection.execute(
                text("SELECT 1 FROM query.projector_checkpoint WHERE singleton = true")
            )
        return {"status": "ready", "service": "ScalePulse Analytics Query"}

    @app.get("/api/v1/tenants/{tenant_id}/stats")
    async def tenant_stats(
        tenant_id: UUID,
        start: datetime,
        end: datetime,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    ) -> list[dict[str, object]]:
        engine = app.state.database_engine
        if engine is None:
            raise HTTPException(status_code=503, detail="database_not_configured")
        if start >= end:
            raise HTTPException(status_code=422, detail="start_must_precede_end")
        async with engine.connect() as connection:
            result = await connection.execute(
                text(
                    "SELECT minute, tenant_id, route_template, request_count, error_count, "
                    "latency_sum_microseconds, max_latency_microseconds "
                    "FROM query.request_stats_minute "
                    "WHERE tenant_id = :tenant_id AND minute >= :start AND minute < :end "
                    "ORDER BY minute DESC, route_template LIMIT :limit"
                ),
                {"tenant_id": tenant_id, "start": start, "end": end, "limit": limit},
            )
            return [dict(row) for row in result.mappings()]

    return app


app = create_app()
