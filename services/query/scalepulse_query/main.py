import asyncio
import base64
import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import httpx
from aiokafka import AIOKafkaConsumer
from fastapi import FastAPI, HTTPException, Query
from google.protobuf.message import DecodeError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from scalepulse_proto.scalepulse.v2 import telemetry_pb2
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from scalepulse_query.projector import apply_feed_page, current_checkpoint

logger = logging.getLogger(__name__)
KAFKA_TOPIC = "telemetry.events.v2"


def cache_json_default(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    raise TypeError(f"unsupported cache value: {type(value).__name__}")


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


async def consume_kafka_forever(engine: AsyncEngine, bootstrap_servers: str) -> None:
    consumer = AIOKafkaConsumer(
        KAFKA_TOPIC,
        bootstrap_servers=bootstrap_servers,
        group_id="scalepulse-query-v2",
        enable_auto_commit=False,
        auto_offset_reset="earliest",
    )
    await consumer.start()
    try:
        async for message in consumer:
            stored = telemetry_pb2.StoredTelemetryEvent()
            try:
                stored.ParseFromString(message.value)
                event = stored.event
                await apply_feed_page(
                    engine,
                    [
                        {
                            "global_position": stored.global_position,
                            "payload": base64.b64encode(event.SerializeToString()).decode("ascii"),
                        }
                    ],
                )
                await consumer.commit()
            except (DecodeError, SQLAlchemyError, ValueError) as error:
                logger.error("Kafka telemetry projection failed (%s)", type(error).__name__)
                await asyncio.sleep(0.5)
                consumer.seek(message.topic_partition, message.offset)
    finally:
        await consumer.stop()


def create_app(
    database_url: str | None = None,
    ingest_url: str | None = None,
    ingest_token: str | None = None,
    redis_url: str | None = None,
) -> FastAPI:
    database_url = database_url or os.environ.get("SCALEPULSE_DATABASE_URL")
    ingest_url = ingest_url or os.environ.get("SCALEPULSE_INGEST_URL")
    ingest_token = (
        ingest_token if ingest_token is not None else os.environ.get("SCALEPULSE_INGEST_TOKEN")
    )
    kafka_bootstrap_servers = os.environ.get("SCALEPULSE_KAFKA_BOOTSTRAP_SERVERS")
    redis_url = redis_url or os.environ.get("SCALEPULSE_REDIS_URL")
    cache_ttl = int(os.environ.get("SCALEPULSE_QUERY_CACHE_TTL_SECONDS", "2"))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine: AsyncEngine | None = (
            create_async_engine(database_url, pool_pre_ping=True) if database_url else None
        )
        redis_client: Redis | None = (
            Redis.from_url(
                redis_url,
                decode_responses=True,
                socket_connect_timeout=1,
                socket_timeout=1,
                max_connections=128,
            )
            if redis_url
            else None
        )
        app.state.database_engine = engine
        app.state.redis_client = redis_client
        app.state.cache_ttl = cache_ttl
        task = None
        if engine is not None and kafka_bootstrap_servers:
            task = asyncio.create_task(consume_kafka_forever(engine, kafka_bootstrap_servers))
        elif engine is not None and ingest_url and ingest_token:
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
            if redis_client is not None:
                await redis_client.aclose()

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
        cache_key = f"query:tenant-stats:{tenant_id}:{start.isoformat()}:{end.isoformat()}:{limit}"
        redis_client: Redis | None = app.state.redis_client
        if redis_client is not None:
            try:
                cached = await redis_client.get(cache_key)
                if cached is not None:
                    return json.loads(cached)
            except RedisError as error:
                logger.warning(
                    "query cache read failed (%s); falling back to PostgreSQL",
                    type(error).__name__,
                )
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
            records = [dict(row) for row in result.mappings()]
        if redis_client is not None:
            try:
                await redis_client.set(
                    cache_key,
                    json.dumps(records, default=cache_json_default),
                    ex=app.state.cache_ttl,
                )
            except RedisError as error:
                logger.warning("query cache write failed (%s)", type(error).__name__)
        return records

    return app


app = create_app()
