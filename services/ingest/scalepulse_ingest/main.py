import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from scalepulse_ingest.api import router


def create_app(
    database_url: str | None = None,
    internal_token: str | None = None,
) -> FastAPI:
    database_url = database_url or os.environ.get("SCALEPULSE_DATABASE_URL")
    internal_token = (
        internal_token if internal_token is not None else os.environ.get("SCALEPULSE_INGEST_TOKEN")
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine: AsyncEngine | None = (
            create_async_engine(database_url, pool_pre_ping=True) if database_url else None
        )
        app.state.database_engine = engine
        app.state.internal_token = internal_token
        try:
            yield
        finally:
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
