import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from scalepulse_ingest.api import router
from scalepulse_ingest.kafka_outbox import relay_outbox


def create_app(
    database_url: str | None = None,
    internal_token: str | None = None,
) -> FastAPI:
    database_url = database_url or os.environ.get("SCALEPULSE_DATABASE_URL")
    internal_token = (
        internal_token if internal_token is not None else os.environ.get("SCALEPULSE_INGEST_TOKEN")
    )
    kafka_bootstrap_servers = os.environ.get("SCALEPULSE_KAFKA_BOOTSTRAP_SERVERS")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine: AsyncEngine | None = (
            create_async_engine(database_url, pool_pre_ping=True) if database_url else None
        )
        app.state.database_engine = engine
        app.state.internal_token = internal_token
        app.state.kafka_enabled = bool(kafka_bootstrap_servers)
        relay_task: asyncio.Task[None] | None = None
        if engine is not None and kafka_bootstrap_servers:
            relay_task = asyncio.create_task(relay_outbox(engine, kafka_bootstrap_servers))
        try:
            yield
        finally:
            if relay_task is not None:
                relay_task.cancel()
                try:
                    await relay_task
                except asyncio.CancelledError:
                    pass
            if engine is not None:
                await engine.dispose()

    app = FastAPI(title="ScalePulse Telemetry Ingest", version="0.1.0", lifespan=lifespan)
    app.include_router(router)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "healthy", "service": "ScalePulse Telemetry Ingest"}

    @app.get("/ready")
    async def ready() -> dict[str, str]:
        engine = app.state.database_engine
        if engine is None:
            raise HTTPException(status_code=503, detail="database_not_configured")
        async with engine.connect() as connection:
            await connection.execute(
                text("SELECT 1 FROM ingest.feed_position WHERE singleton = true")
            )
        return {"status": "ready", "service": "ScalePulse Telemetry Ingest"}

    return app


app = create_app()
