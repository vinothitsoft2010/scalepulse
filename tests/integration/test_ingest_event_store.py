import os
import uuid
from datetime import UTC, datetime

import psycopg
import pytest
from fastapi.testclient import TestClient
from scalepulse_ingest.main import create_app
from scalepulse_proto.scalepulse.v2 import telemetry_pb2


def make_event(
    tenant_id: uuid.UUID, event_id: uuid.UUID, route: str
) -> telemetry_pb2.TelemetryEvent:
    event = telemetry_pb2.TelemetryEvent(
        event_id=event_id.bytes,
        tenant_id=tenant_id.bytes,
        api_key_id=uuid.uuid4().bytes,
        route_template=route,
        method="GET",
        status_code=200,
        latency_microseconds=900,
        request_bytes=32,
        response_bytes=48,
        outcome=telemetry_pb2.REQUEST_OUTCOME_ALLOWED,
        trace_id=uuid.uuid4().bytes,
        producer_version="integration-test",
    )
    event.occurred_at.FromDatetime(datetime.now(UTC))
    return event


def test_event_append_idempotency_order_and_append_only() -> None:
    database_url = os.environ["SCALEPULSE_DATABASE_URL"]
    token = "integration-ingest-token-" + uuid.uuid4().hex
    tenant_id = uuid.uuid4()
    events = [
        make_event(tenant_id, uuid.uuid4(), "/api/v1/resource/one"),
        make_event(tenant_id, uuid.uuid4(), "/api/v1/resource/two"),
    ]
    batch = telemetry_pb2.TelemetryBatch(events=events).SerializeToString()
    with psycopg.connect(database_url.replace("+psycopg", "")) as connection:
        start_position = connection.execute(
            "SELECT last_position FROM ingest.feed_position WHERE singleton = true"
        ).fetchone()[0]

    with TestClient(create_app(database_url, token)) as client:
        unauthorized = client.post(
            "/internal/v1/events",
            content=batch,
            headers={"Content-Type": "application/x-protobuf"},
        )
        assert unauthorized.status_code == 401

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/x-protobuf",
        }
        appended = client.post("/internal/v1/events", content=batch, headers=headers)
        assert appended.status_code == 200, appended.text
        assert appended.json()["accepted"] == 2
        assert appended.json()["duplicates"] == 0

        duplicate = client.post("/internal/v1/events", content=batch, headers=headers)
        assert duplicate.status_code == 200, duplicate.text
        assert duplicate.json()["accepted"] == 0
        assert duplicate.json()["duplicates"] == 2

        feed = client.get(
            f"/internal/v1/events?after_position={start_position}&limit=100",
            headers=headers,
        )
        assert feed.status_code == 200, feed.text
        by_id = {row["event_id"]: row for row in feed.json()["events"]}
        first = by_id[str(uuid.UUID(bytes=events[0].event_id))]
        second = by_id[str(uuid.UUID(bytes=events[1].event_id))]
        assert first["global_position"] < second["global_position"]
        assert (first["stream_version"], second["stream_version"]) == (1, 2)

    with psycopg.connect(database_url.replace("+psycopg", "")) as connection:
        with pytest.raises(psycopg.errors.RaiseException):
            connection.execute(
                "UPDATE ingest.events SET event_type = 'mutated' WHERE event_id = %s",
                (uuid.UUID(bytes=events[0].event_id),),
            )
        connection.rollback()
