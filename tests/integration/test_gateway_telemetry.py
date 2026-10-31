import asyncio
import hashlib
import hmac
import os

import httpx
import psycopg
import pytest
from dotenv import dotenv_values


def test_gateway_event_reaches_query_projection() -> None:
    if os.getenv("SCALEPULSE_TELEMETRY_INTEGRATION") != "1":
        pytest.skip("set SCALEPULSE_TELEMETRY_INTEGRATION=1 with the stack running")

    env = dotenv_values(".env")
    api_key = env.get("SCALEPULSE_BENCH_API_KEY")
    pepper = env.get("SCALEPULSE_API_KEY_PEPPER")
    database_url = env.get("SCALEPULSE_DATABASE_URL")
    if not api_key or not pepper or not database_url:
        pytest.skip("benchmark key, pepper, and database URL must be configured")

    digest = hmac.new(pepper.encode(), api_key.encode(), hashlib.sha256).digest()
    postgres_url = database_url.replace("+psycopg", "")
    with psycopg.connect(postgres_url) as connection:
        row = connection.execute(
            "SELECT tenant_id FROM api_keys WHERE key_digest = %s AND revoked_at IS NULL",
            (digest,),
        ).fetchone()
        assert row is not None, "benchmark key is not active in PostgreSQL"
        tenant_id = row[0]
        start_count = connection.execute(
            "SELECT coalesce(sum(request_count), 0) FROM query.request_stats_minute "
            "WHERE tenant_id = %s AND route_template = '/api/v1/resource'",
            (tenant_id,),
        ).fetchone()[0]

    async def send_request() -> int:
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.get(
                "http://localhost:8000/api/v1/resource",
                headers={"X-API-Key": api_key},
            )
            return response.status_code

    assert asyncio.run(send_request()) == 200

    async def wait_for_projection() -> int:
        deadline = asyncio.get_running_loop().time() + 5
        while asyncio.get_running_loop().time() < deadline:
            with psycopg.connect(postgres_url) as connection:
                count = connection.execute(
                    "SELECT coalesce(sum(request_count), 0) FROM query.request_stats_minute "
                    "WHERE tenant_id = %s AND route_template = '/api/v1/resource'",
                    (tenant_id,),
                ).fetchone()[0]
            if count > start_count:
                return int(count)
            await asyncio.sleep(0.1)
        raise AssertionError("telemetry event was not projected within five seconds")

    assert asyncio.run(wait_for_projection()) == start_count + 1
