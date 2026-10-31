import argparse
import asyncio
import os

import httpx
from scalepulse_query.projector import apply_feed_page
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


async def replay(page_size: int) -> int:
    database_url = os.environ.get("SCALEPULSE_DATABASE_URL")
    ingest_url = os.environ.get("SCALEPULSE_INGEST_URL", "http://localhost:8010")
    ingest_token = os.environ.get("SCALEPULSE_INGEST_TOKEN")
    if not database_url or not ingest_token:
        raise RuntimeError("SCALEPULSE_DATABASE_URL and SCALEPULSE_INGEST_TOKEN are required")

    engine = create_async_engine(database_url, pool_pre_ping=True)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM query.request_stats_minute"))
            await connection.execute(
                text(
                    "UPDATE query.projector_checkpoint "
                    "SET last_global_position = 0, updated_at = now() WHERE singleton = true"
                )
            )

        headers = {"Authorization": f"Bearer {ingest_token}"}
        position = 0
        replayed = 0
        async with httpx.AsyncClient(timeout=10) as client:
            while True:
                response = await client.get(
                    f"{ingest_url.rstrip('/')}/internal/v1/events",
                    params={"after_position": position, "limit": page_size},
                    headers=headers,
                )
                response.raise_for_status()
                events = response.json()["events"]
                if not events:
                    break
                position = await apply_feed_page(engine, events)
                replayed += len(events)
        print(f"Replayed {replayed} events; checkpoint={position}")
        return replayed
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Rebuild the query read model from the ingest event feed."
    )
    parser.add_argument("--page-size", type=int, default=500)
    args = parser.parse_args()
    if args.page_size < 1 or args.page_size > 1000:
        parser.error("--page-size must be between 1 and 1000")
    asyncio.run(replay(args.page_size))


if __name__ == "__main__":
    main()
