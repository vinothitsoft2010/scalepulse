import os
import time
import uuid
from datetime import UTC, datetime
from time import perf_counter

import psycopg
from psycopg.conninfo import make_conninfo

SUBSCRIPTION = "scalepulse_replication_subscription"


def connection_string(port: int, password: str) -> str:
    return make_conninfo(
        host="127.0.0.1",
        port=port,
        dbname=os.environ.get("SCALEPULSE_REPLICATION_DB", "scalepulse_replication"),
        user=os.environ.get("SCALEPULSE_REPLICATION_POSTGRES_USER", "postgres"),
        password=password,
    )


def main() -> None:
    password = os.environ.get(
        "SCALEPULSE_REPLICATION_POSTGRES_PASSWORD", "replication-local-postgres"
    )
    primary = connection_string(55432, password)
    replica = connection_string(55433, password)
    marker_id = uuid.uuid4()
    payload = f"day23-{marker_id}"

    with psycopg.connect(replica, autocommit=True) as connection:
        connection.execute(f"ALTER SUBSCRIPTION {SUBSCRIPTION} ENABLE")
        connection.execute(f"ALTER SUBSCRIPTION {SUBSCRIPTION} DISABLE")

    try:
        with psycopg.connect(primary) as connection:
            connection.execute(
                "INSERT INTO public.replication_probe (id, payload) VALUES (%s, %s)",
                (marker_id, payload),
            )
        with psycopg.connect(replica) as connection:
            stale_row = connection.execute(
                "SELECT payload FROM public.replication_probe WHERE id = %s",
                (marker_id,),
            ).fetchone()
        read_state = "stale" if stale_row is None else "visible"
        print(f"read_after_write_while_replication_paused={read_state}")
    finally:
        with psycopg.connect(replica, autocommit=True) as connection:
            connection.execute(f"ALTER SUBSCRIPTION {SUBSCRIPTION} ENABLE")

    started = perf_counter()
    deadline = started + 10
    while perf_counter() < deadline:
        with psycopg.connect(replica) as connection:
            row = connection.execute(
                "SELECT payload, created_at FROM public.replication_probe WHERE id = %s",
                (marker_id,),
            ).fetchone()
        if row is not None:
            elapsed_ms = (perf_counter() - started) * 1000
            lag_ms = (datetime.now(UTC) - row[1]).total_seconds() * 1000
            print(
                f"replica_caught_up=true elapsed_ms={elapsed_ms:.2f} observed_lag_ms={lag_ms:.2f}"
            )
            return
        time.sleep(0.1)
    raise SystemExit("replica did not catch up within 10 seconds")


if __name__ == "__main__":
    main()
