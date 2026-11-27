import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.api import health
from app.api.v1 import admin
from app.api.v1 import router as v1
from app.core.config import Settings, get_settings
from app.core.database import create_database_engine, create_redis_client
from app.core.rate_limit import RedisSlidingWindowLimiter
from app.core.telemetry import TelemetryEmitter
from app.middleware.latency import LatencyHeaderMiddleware
from app.middleware.telemetry import TelemetryMiddleware


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine: AsyncEngine | None = create_database_engine(settings.database_url)
        redis_client: Redis | None = create_redis_client(
            settings.redis_url, settings.redis_max_connections
        )
        app.state.database_engine = engine
        app.state.redis_client = redis_client
        app.state.rate_limiter = (
            RedisSlidingWindowLimiter(redis_client) if redis_client is not None else None
        )
        emitter: TelemetryEmitter | None = None
        telemetry_worker: asyncio.Task[None] | None = None
        if (
            settings.telemetry_enabled
            and settings.ingest_url
            and settings.ingest_token is not None
            and settings.ingest_token.get_secret_value()
        ):
            emitter = TelemetryEmitter(
                settings.ingest_url,
                settings.ingest_token.get_secret_value(),
                queue_size=settings.telemetry_queue_size,
                batch_size=settings.telemetry_batch_size,
                flush_interval_ms=settings.telemetry_flush_interval_ms,
                circuit_failure_threshold=settings.telemetry_circuit_failure_threshold,
                circuit_reset_timeout_seconds=settings.telemetry_circuit_reset_timeout_seconds,
            )
            telemetry_worker = asyncio.create_task(emitter.run())
        app.state.telemetry_emitter = emitter
        try:
            yield
        finally:
            if emitter is not None and telemetry_worker is not None:
                await emitter.close(telemetry_worker)
            if engine is not None:
                await engine.dispose()
            if redis_client is not None:
                await redis_client.aclose()

    app = FastAPI(title=settings.app_name, version=settings.version, lifespan=lifespan)
    app.state.settings = settings

    app.add_middleware(LatencyHeaderMiddleware)
    app.add_middleware(TelemetryMiddleware)

    app.include_router(health.router)
    app.include_router(v1.router, prefix="/api/v1")
    app.include_router(admin.router, prefix="/api/v1")
    return app


app = create_app()
