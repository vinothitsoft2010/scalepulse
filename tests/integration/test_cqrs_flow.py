import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
from fastapi.testclient import TestClient
from redis import Redis
from scalepulse_ingest.main import create_app as create_ingest_app
from scalepulse_proto.scalepulse.v2 import telemetry_pb2
from scalepulse_query.main import create_app as create_query_app
from scalepulse_query.projector import apply_feed_page
from sqlalchemy.ext.asyncio import create_async_engine


def make_event(tenant_id: UUID, status_code: int, latency_us: int) -> telemetry_pb2.TelemetryEvent:
    event = telemetry_pb2.TelemetryEvent(
        event_id=uuid.uuid4().bytes,
        tenant_id=tenant_id.bytes,
        api_key_id=uuid.uuid4().bytes,
        route_template="/api/v1/resource",
        method="GET",
        status_code=status_code,
        latency_microseconds=latency_us,
        request_bytes=40,
        response_bytes=60,
        outcome=(
            telemetry_pb2.REQUEST_OUTCOME_UPSTREAM_ERROR
            if status_code >= 500
            else telemetry_pb2.REQUEST_OUTCOME_ALLOWED
        ),
        trace_id=uuid.uuid4().bytes,
        producer_version="integration-test",
    )
    event.occurred_at.FromDatetime(datetime.now(UTC))
    return event


def test_ingest_feed_projects_to_query_read_model_idempotently() -> None:
    database_url = os.environ["SCALEPULSE_DATABASE_URL"]
    token = "integration-ingest-" + uuid.uuid4().hex
    tenant_id = uuid.uuid4()
    events = [make_event(tenant_id, 200, 1000), make_event(tenant_id, 503, 3000)]
    batch = telemetry_pb2.TelemetryBatch(events=events).SerializeToString()
    with psycopg.connect(database_url.replace("+psycopg", "")) as connection:
        checkpoint = connection.execute(
            "SELECT last_global_position FROM query.projector_checkpoint WHERE singleton = true"
        ).fetchone()[0]

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/x-protobuf",
    }
    with TestClient(create_ingest_app(database_url, token)) as ingest:
        appended = ingest.post("/internal/v1/events", content=batch, headers=headers)
        assert appended.status_code == 200, appended.text
        assert appended.json()["accepted"] == 2
        feed_response = ingest.get(
            f"/internal/v1/events?after_position={checkpoint}&limit=1000",
            headers=headers,
        )
        assert feed_response.status_code == 200, feed_response.text
        feed_events = feed_response.json()["events"]
        feed_event_ids = {row["event_id"] for row in feed_events}
        assert {str(uuid.UUID(bytes=event.event_id)) for event in events} <= feed_event_ids

    async def project_twice() -> None:
        engine = create_async_engine(database_url, pool_pre_ping=True)
        try:
            first_position = await apply_feed_page(engine, feed_events)
            second_position = await apply_feed_page(engine, feed_events)
            assert first_position == second_position
        finally:
            await engine.dispose()

    asyncio.run(project_twice())

    start = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=1)
    end = start + timedelta(minutes=3)
    redis_url = os.getenv("SCALEPULSE_REDIS_URL", "redis://localhost:6379/0")
    query_settings = {"database_url": database_url, "redis_url": redis_url}
    with TestClient(create_query_app(**query_settings)) as query:
        response = query.get(
            f"/api/v1/tenants/{tenant_id}/stats",
            params={"start": start.isoformat(), "end": end.isoformat()},
        )
        cached_response = query.get(
            f"/api/v1/tenants/{tenant_id}/stats",
            params={"start": start.isoformat(), "end": end.isoformat()},
        )
    assert response.status_code == 200, response.text
    response_rows = response.json()
    cached_rows = cached_response.json()
    differences = {
        key: (response_rows[0].get(key), cached_rows[0].get(key))
        for key in response_rows[0]
        if response_rows[0].get(key) != cached_rows[0].get(key)
    }
    assert cached_rows == response_rows, differences
    rows = response_rows
    assert len(rows) == 1
    assert rows[0]["request_count"] == 2
    assert rows[0]["error_count"] == 1
    assert int(rows[0]["latency_sum_microseconds"]) == 4000
    assert rows[0]["max_latency_microseconds"] == 3000

    cache_key = f"query:tenant-stats:{tenant_id}:{start.isoformat()}:{end.isoformat()}:100"
    cache = Redis.from_url(redis_url, decode_responses=True)
    try:
        assert cache.get(cache_key) is not None
    finally:
        cache.delete(cache_key)
        cache.close()
