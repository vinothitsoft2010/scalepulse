import asyncio
import uuid
from datetime import UTC, datetime

import httpx
from app.core.telemetry import TelemetryEmitter, make_telemetry_event
from app.middleware.telemetry import TelemetryMiddleware
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from scalepulse_proto.scalepulse.v2 import telemetry_pb2


def make_event() -> telemetry_pb2.TelemetryEvent:
    event = make_telemetry_event(
        tenant_id=str(uuid.uuid4()),
        api_key_id=str(uuid.uuid4()),
        route_template="/api/v1/resource",
        method="GET",
        status_code=200,
        latency_microseconds=1000,
        request_bytes=0,
        response_bytes=42,
    )
    event.occurred_at.FromDatetime(datetime.now(UTC))
    return event


def test_emitter_batches_events_to_protobuf_without_blocking() -> None:
    async def exercise() -> None:
        sent_batches: list[telemetry_pb2.TelemetryBatch] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["content-type"] == "application/x-protobuf"
            batch = telemetry_pb2.TelemetryBatch()
            batch.ParseFromString(request.content)
            sent_batches.append(batch)
            return httpx.Response(202)

        transport = httpx.MockTransport(handler)
        emitter = TelemetryEmitter(
            "http://ingest.test",
            "internal-test-token",
            batch_size=2,
            flush_interval_ms=10,
            transport=transport,
        )
        worker = asyncio.create_task(emitter.run())
        assert emitter.offer(make_event())
        assert emitter.offer(make_event())
        await asyncio.wait_for(emitter.queue.join(), timeout=2)
        await emitter.close(worker)

        assert len(sent_batches) == 1
        assert len(sent_batches[0].events) == 2

    asyncio.run(exercise())


def test_emitter_drops_when_bounded_queue_is_full() -> None:
    async def exercise() -> None:
        emitter = TelemetryEmitter("http://ingest.test", "internal-test-token", queue_size=1)
        assert emitter.offer(make_event())
        assert not emitter.offer(make_event())
        assert emitter.dropped_events == 1
        await emitter._client.aclose()

    asyncio.run(exercise())


def test_telemetry_middleware_offers_completed_response_event() -> None:
    class FakeEmitter:
        def __init__(self) -> None:
            self.events: list[telemetry_pb2.TelemetryEvent] = []

        def offer(self, event: telemetry_pb2.TelemetryEvent) -> bool:
            self.events.append(event)
            return True

    app = FastAPI()
    emitter = FakeEmitter()
    app.state.telemetry_emitter = emitter
    app.add_middleware(TelemetryMiddleware)

    @app.get("/resource")
    async def resource(request: Request) -> dict[str, str]:
        request.state.tenant_id = str(uuid.uuid4())
        request.state.api_key_id = str(uuid.uuid4())
        return {"status": "success"}

    with TestClient(app) as client:
        response = client.get("/resource")

    assert response.status_code == 200
    assert len(emitter.events) == 1
    assert emitter.events[0].route_template == "/resource"
    assert emitter.events[0].status_code == 200
    assert emitter.events[0].response_bytes > 0
