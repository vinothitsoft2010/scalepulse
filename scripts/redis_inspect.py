import argparse
import asyncio
import json
import os
from collections import Counter

from redis.asyncio import Redis


async def inspect(redis_url: str, max_keys: int) -> dict[str, object]:
    client = Redis.from_url(redis_url, decode_responses=True)
    try:
        server = await client.info("server")
        memory = await client.info("memory")
        clients = await client.info("clients")
        replication = await client.info("replication")
        cluster = await client.info("cluster")
        type_counts: Counter[str] = Counter()
        sampled = 0
        sampled_bytes = 0

        async for key in client.scan_iter(match="scalepulse:*", count=500):
            if sampled >= max_keys:
                break
            key_type = await client.type(key)
            type_counts[key_type] += 1
            sampled_bytes += await client.memory_usage(key) or 0
            sampled += 1

        return {
            "redis_version": server.get("redis_version"),
            "role": replication.get("role"),
            "connected_clients": clients.get("connected_clients"),
            "used_memory_bytes": memory.get("used_memory"),
            "maxmemory_bytes": memory.get("maxmemory"),
            "maxmemory_policy": memory.get("maxmemory_policy"),
            "cluster_enabled": cluster.get("cluster_enabled", 0),
            "scale_pulse_keys_sampled": sampled,
            "sampled_key_memory_bytes": sampled_bytes,
            "sampled_key_types": dict(type_counts),
            "sample_limit": max_keys,
        }
    finally:
        await client.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect Redis capacity and ScalePulse key types.")
    parser.add_argument("--max-keys", type=int, default=10_000)
    args = parser.parse_args()
    if args.max_keys < 1:
        parser.error("--max-keys must be positive")
    redis_url = os.environ.get("SCALEPULSE_REDIS_URL", "redis://localhost:6379/0")
    print(json.dumps(asyncio.run(inspect(redis_url, args.max_keys)), indent=2))


if __name__ == "__main__":
    main()
