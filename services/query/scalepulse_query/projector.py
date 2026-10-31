import base64
import uuid
from datetime import UTC
from typing import Any

from scalepulse_proto.scalepulse.v2 import telemetry_pb2
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


async def current_checkpoint(engine: AsyncEngine) -> int:
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT last_global_position FROM query.projector_checkpoint WHERE singleton = true"
            )
        )
        return int(result.scalar_one())


async def apply_feed_page(engine: AsyncEngine, events: list[dict[str, Any]]) -> int:
    async with engine.begin() as connection:
        checkpoint_result = await connection.execute(
            text(
                "SELECT last_global_position FROM query.projector_checkpoint "
                "WHERE singleton = true FOR UPDATE"
            )
        )
        position = int(checkpoint_result.scalar_one())
        initial_position = position

        for row in events:
            global_position = int(row["global_position"])
            if global_position <= position:
                continue
            if global_position != position + 1:
                raise ValueError(f"event feed gap: expected {position + 1}, got {global_position}")

            event = telemetry_pb2.TelemetryEvent()
            event.ParseFromString(base64.b64decode(row["payload"], validate=True))
            if len(event.tenant_id) != 16 or not event.HasField("occurred_at"):
                raise ValueError("invalid telemetry event in feed")
            minute = event.occurred_at.ToDatetime(tzinfo=UTC).replace(second=0, microsecond=0)
            tenant_id = uuid.UUID(bytes=event.tenant_id)
            error_count = int(event.status_code >= 500)
            await connection.execute(
                text(
                    "INSERT INTO query.request_stats_minute "
                    "(minute, tenant_id, route_template, request_count, error_count, "
                    "latency_sum_microseconds, max_latency_microseconds) "
                    "VALUES (:minute, :tenant_id, :route_template, 1, :error_count, "
                    ":latency, :latency) "
                    "ON CONFLICT (minute, tenant_id, route_template) DO UPDATE SET "
                    "request_count = query.request_stats_minute.request_count + 1, "
                    "error_count = query.request_stats_minute.error_count + EXCLUDED.error_count, "
                    "latency_sum_microseconds = "
                    "query.request_stats_minute.latency_sum_microseconds "
                    "+ EXCLUDED.latency_sum_microseconds, "
                    "max_latency_microseconds = GREATEST("
                    "query.request_stats_minute.max_latency_microseconds, "
                    "EXCLUDED.max_latency_microseconds)"
                ),
                {
                    "minute": minute,
                    "tenant_id": tenant_id,
                    "route_template": event.route_template,
                    "error_count": error_count,
                    "latency": event.latency_microseconds,
                },
            )
            position = global_position

        if position != initial_position:
            await connection.execute(
                text(
                    "UPDATE query.projector_checkpoint SET last_global_position = :position, "
                    "updated_at = now() WHERE singleton = true"
                ),
                {"position": position},
            )
    return position
