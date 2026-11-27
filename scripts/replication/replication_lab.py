import os
import time
import uuid
from datetime import UTC, datetime
from time import perf_counter

import psycopg
from psycopg.conninfo import make_conninfo


def connection_string(port: int, password: str) -> str:
    return make_conninfo(
        host="127.0.0.1",
        port=port,
        dbname=os.environ.get("SCALEPULSE_REPLICATION_DB", "scalepulse_replication"),
        user=os.environ.get("SCALEPULSE_REPLICATION_POSTGRES_USER", "postgres"),
        password=password,
    )


def main() -> None:
    postgres_password = os.environ.get(
        "SCALEPULSE_REPLICATION_POSTGRES_PASSWORD", "replication-local-postgres"
    )
    primary = connection_string(55432, postgres_password)
    replica = connection_string(55433, postgres_password)
    event_id = uuid.uuid4()
    payload = f"day22-{event_id}"

    with psycopg.connect(primary) as connection:
        connection.execute(
            "INSERT INTO public.replication_probe (id, payload) VALUES (%s, %s)",
            (event_id, payload),
        )

    started = perf_counter()
    deadline = started + 10
    while perf_counter() < deadline:
        try:
            with psycopg.connect(replica) as connection:
                row = connection.execute(
                    "SELECT payload, created_at FROM public.replication_probe WHERE id = %s",
                    (event_id,),
                ).fetchone()
            if row is not None:
                lag_ms = (datetime.now(UTC) - row[1]).total_seconds() * 1000
                elapsed_ms = (perf_counter() - started) * 1000
                print(f"replication=visible lag_ms={lag_ms:.2f} elapsed_ms={elapsed_ms:.2f}")
                return
        except psycopg.Error as error:
            print(f"replica_query=retry error={type(error).__name__}")
        time.sleep(0.1)
    raise SystemExit("replica did not receive the test row within 10 seconds")


if __name__ == "__main__":
    main()
