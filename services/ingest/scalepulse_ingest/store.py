import base64
import uuid
from datetime import UTC
from typing import Any

from scalepulse_proto.scalepulse.v2 import telemetry_pb2
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


class InvalidTelemetryEvent(ValueError):
    pass


def validate_event(event: telemetry_pb2.TelemetryEvent) -> tuple[uuid.UUID, uuid.UUID]:
    if len(event.event_id) != 16 or len(event.tenant_id) != 16:
        raise InvalidTelemetryEvent("event_id and tenant_id must be 16-byte UUIDs")
    if not event.HasField("occurred_at"):
        raise InvalidTelemetryEvent("occurred_at is required")
    if not event.route_template or not event.method:
        raise InvalidTelemetryEvent("route_template and method are required")
    return uuid.UUID(bytes=event.event_id), uuid.UUID(bytes=event.tenant_id)


async def append_batch(
    engine: AsyncEngine,
    events: list[telemetry_pb2.TelemetryEvent],
    publish_to_kafka: bool = False,
) -> dict[str, int]:
    validated = [(event, *validate_event(event)) for event in events]
    accepted = 0
    duplicates = 0
    async with engine.begin() as connection:
        position_row = await connection.execute(
            text("SELECT last_position FROM ingest.feed_position WHERE singleton = true FOR UPDATE")
        )
        position = int(position_row.scalar_one())

        for event, event_id, stream_id in validated:
            existing = await connection.execute(
                text("SELECT global_position FROM ingest.events WHERE event_id = :event_id"),
                {"event_id": event_id},
            )
            if existing.scalar_one_or_none() is not None:
                duplicates += 1
                continue

            version_result = await connection.execute(
                text(
                    "INSERT INTO ingest.stream_versions (stream_id, last_version) "
                    "VALUES (:stream_id, 1) "
                    "ON CONFLICT (stream_id) DO UPDATE "
                    "SET last_version = ingest.stream_versions.last_version + 1 "
                    "RETURNING last_version"
                ),
                {"stream_id": stream_id},
            )
            stream_version = int(version_result.scalar_one())
            position += 1
            await connection.execute(
                text(
                    "INSERT INTO ingest.events "
                    "(global_position, stream_id, stream_version, event_id, event_type, "
                    "schema_version, occurred_at, payload) "
                    "VALUES (:global_position, :stream_id, :stream_version, :event_id, "
                    ":event_type, :schema_version, :occurred_at, :payload)"
                ),
                {
                    "global_position": position,
                    "stream_id": stream_id,
                    "stream_version": stream_version,
                    "event_id": event_id,
                    "event_type": "scalepulse.telemetry.request",
                    "schema_version": 2,
                    "occurred_at": event.occurred_at.ToDatetime(tzinfo=UTC),
                    "payload": event.SerializeToString(),
                },
            )
            if publish_to_kafka:
                stored_event = telemetry_pb2.StoredTelemetryEvent(
                    global_position=position,
                    stream_id=stream_id.bytes,
                    stream_version=stream_version,
                    event=event,
                )
                await connection.execute(
                    text(
                        "INSERT INTO ingest.kafka_outbox "
                        "(global_position, tenant_id, payload) "
                        "VALUES (:global_position, :tenant_id, :payload)"
                    ),
                    {
                        "global_position": position,
                        "tenant_id": stream_id,
                        "payload": stored_event.SerializeToString(),
                    },
                )
            accepted += 1

        if accepted:
            await connection.execute(
                text(
                    "UPDATE ingest.feed_position SET last_position = :position "
                    "WHERE singleton = true"
                ),
                {"position": position},
            )
    return {"accepted": accepted, "duplicates": duplicates, "latest_position": position}


async def read_feed(engine: AsyncEngine, after_position: int, limit: int) -> list[dict[str, Any]]:
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT global_position, stream_id, stream_version, event_id, event_type, "
                "schema_version, occurred_at, recorded_at, payload "
                "FROM ingest.events WHERE global_position > :after_position "
                "ORDER BY global_position LIMIT :limit"
            ),
            {"after_position": after_position, "limit": limit},
        )
        rows = result.mappings().all()
    return [
        {
            "global_position": row["global_position"],
            "stream_id": str(row["stream_id"]),
            "stream_version": row["stream_version"],
            "event_id": str(row["event_id"]),
            "event_type": row["event_type"],
            "schema_version": row["schema_version"],
            "occurred_at": row["occurred_at"].isoformat(),
            "recorded_at": row["recorded_at"].isoformat(),
            "payload": base64.b64encode(row["payload"]).decode("ascii"),
        }
        for row in rows
    ]
