import asyncio
import logging

from aiokafka import AIOKafkaProducer
from aiokafka.errors import KafkaError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)
TOPIC = "telemetry.events.v2"


async def relay_outbox(engine: AsyncEngine, bootstrap_servers: str) -> None:
    producer = AIOKafkaProducer(
        bootstrap_servers=bootstrap_servers,
        acks="all",
        enable_idempotence=True,
        compression_type="gzip",
    )
    await producer.start()
    try:
        while True:
            try:
                async with engine.begin() as connection:
                    result = await connection.execute(
                        text(
                            "SELECT global_position, tenant_id, payload "
                            "FROM ingest.kafka_outbox WHERE published_at IS NULL "
                            "ORDER BY global_position LIMIT 100 FOR UPDATE SKIP LOCKED"
                        )
                    )
                    rows = result.mappings().all()
                    for row in rows:
                        await producer.send_and_wait(
                            TOPIC,
                            value=row["payload"],
                            key=row["tenant_id"].bytes,
                        )
                        await connection.execute(
                            text(
                                "UPDATE ingest.kafka_outbox "
                                "SET published_at = now(), attempts = attempts + 1 "
                                "WHERE global_position = :position"
                            ),
                            {"position": row["global_position"]},
                        )
                if not rows:
                    await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                raise
            except (KafkaError, SQLAlchemyError) as error:
                logger.warning("Kafka outbox relay retrying (%s)", type(error).__name__)
                await asyncio.sleep(0.5)
    finally:
        await producer.stop()
