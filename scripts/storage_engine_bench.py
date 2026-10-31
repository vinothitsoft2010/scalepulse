import argparse
import csv
import os
import re
import subprocess
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter

import psycopg
from sqlalchemy.engine import make_url

KEYSPACE = "scalepulse_dev"
COLUMNS = (
    "tenant_id",
    "bucket_start",
    "shard",
    "occurred_at",
    "event_id",
    "route_template",
    "method",
    "status_code",
    "latency_microseconds",
    "request_bytes",
    "response_bytes",
    "outcome",
)


def docker(*args: str) -> str:
    result = subprocess.run(
        ["docker", "compose", "--profile", "data", *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def cassandra_table_size(table: str) -> int:
    output = docker("exec", "-T", "cassandra", "nodetool", "tablestats", KEYSPACE)
    table_match = re.search(
        rf"Table:\s+{re.escape(table)}\s*(.*?)(?=\n\s*Table:|\n-{{5,}}|\Z)",
        output,
        re.DOTALL,
    )
    if table_match is None:
        raise RuntimeError(f"Cassandra did not report table stats for {table}")
    match = re.search(r"Space used \(live\):\s*([\d,]+)", table_match.group(1))
    if match is None:
        raise RuntimeError(f"Cassandra did not report live SSTable bytes for {table}")
    return int(match.group(1).replace(",", ""))


def make_csv(path: Path, rows: int, tenant_id: uuid.UUID) -> None:
    bucket_start = datetime(2025, 1, 1, tzinfo=UTC)
    with path.open("w", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(COLUMNS)
        for row_number in range(rows):
            occurred_at = bucket_start + timedelta(milliseconds=row_number)
            writer.writerow(
                (
                    str(tenant_id),
                    bucket_start.strftime("%Y-%m-%d %H:%M:%S.%f+0000"),
                    row_number % 16,
                    occurred_at.strftime("%Y-%m-%d %H:%M:%S.%f+0000"),
                    str(uuid.uuid5(tenant_id, str(row_number))),
                    f"/api/v1/resource/{row_number % 32}",
                    "GET",
                    200 + row_number % 5,
                    500 + row_number % 10_000,
                    128 + row_number % 4_096,
                    256 + row_number % 8_192,
                    "allowed",
                )
            )


def create_cassandra_table(table: str) -> None:
    docker(
        "exec",
        "-T",
        "cassandra",
        "cqlsh",
        "-e",
        f"CREATE TABLE IF NOT EXISTS {KEYSPACE}.{table} ("
        "tenant_id uuid, bucket_start timestamp, shard tinyint, occurred_at timestamp, "
        "event_id uuid, route_template text, method text, status_code smallint, "
        "latency_microseconds bigint, request_bytes bigint, response_bytes bigint, outcome text, "
        "PRIMARY KEY ((tenant_id, bucket_start, shard), occurred_at, event_id)"
        ") WITH CLUSTERING ORDER BY (occurred_at DESC, event_id ASC)",
    )


def load_postgres(csv_path: Path, table: str, database_url: str) -> tuple[float, int]:
    url = make_url(database_url).set(drivername="postgresql").render_as_string(hide_password=False)
    qualified_table = f"storage_bench.{table}"
    with psycopg.connect(url) as connection:
        connection.execute("CREATE SCHEMA IF NOT EXISTS storage_bench")
        connection.execute(
            f"CREATE TABLE {qualified_table} ("
            "event_id uuid PRIMARY KEY, tenant_id uuid NOT NULL, "
            "bucket_start timestamptz NOT NULL, shard smallint NOT NULL, "
            "occurred_at timestamptz NOT NULL, route_template text NOT NULL, "
            "method text NOT NULL, status_code smallint NOT NULL, "
            "latency_microseconds bigint NOT NULL, request_bytes bigint NOT NULL, "
            "response_bytes bigint NOT NULL, outcome text NOT NULL)"
        )
        started = perf_counter()
        with connection.cursor() as cursor, csv_path.open() as source:
            with cursor.copy(
                f"COPY {qualified_table} ({', '.join(COLUMNS)}) "
                "FROM STDIN WITH (FORMAT CSV, HEADER TRUE)"
            ) as copy:
                for chunk in source:
                    copy.write(chunk)
        elapsed = perf_counter() - started
        size = connection.execute(
            "SELECT pg_total_relation_size(%s::regclass)", (qualified_table,)
        ).fetchone()[0]
    return elapsed, size


def load_cassandra(csv_path: Path, table: str, rows: int) -> tuple[float, int]:
    container_id = docker("ps", "-q", "cassandra").strip()
    if not container_id:
        raise RuntimeError("Cassandra is not running; start it with `make cassandra-up`")
    container_path = f"/tmp/{table}.csv"
    subprocess.run(["docker", "cp", str(csv_path), f"{container_id}:{container_path}"], check=True)
    create_cassandra_table(table)
    try:
        started = perf_counter()
        output = docker(
            "exec",
            "-T",
            "cassandra",
            "cqlsh",
            "-e",
            f"COPY {KEYSPACE}.{table} ({', '.join(COLUMNS)}) FROM '{container_path}' "
            f"WITH HEADER = TRUE AND NUMPROCESSES = 4",
        )
        if f"{rows} rows imported from 1 files" not in output:
            raise RuntimeError(
                f"Cassandra COPY did not confirm loading {rows} rows: {output.strip()}"
            )
        elapsed = perf_counter() - started
        docker("exec", "-T", "cassandra", "nodetool", "flush", KEYSPACE, table)
        size = cassandra_table_size(table)
    finally:
        docker("exec", "-T", "cassandra", "rm", "-f", container_path)
    return elapsed, size


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compare local PostgreSQL B-tree and Cassandra LSM bulk loads."
    )
    parser.add_argument("--rows", type=int, default=10_000)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.rows < 1:
        parser.error("--rows must be positive")

    database_url = os.environ.get("SCALEPULSE_DATABASE_URL")
    if not database_url:
        parser.error("SCALEPULSE_DATABASE_URL must be set in the environment or .env")

    run_id = uuid.uuid4().hex[:12]
    tenant_id = uuid.uuid4()
    postgres_table = f"events_{run_id}"
    cassandra_table = f"storage_bench_{run_id}"
    output_path = args.output or Path("benchmarks/results") / f"storage-engines-{run_id}.csv"
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="scalepulse-storage-") as temp_dir:
        csv_path = Path(temp_dir) / "telemetry.csv"
        make_csv(csv_path, args.rows, tenant_id)
        try:
            postgres_seconds, postgres_bytes = load_postgres(csv_path, postgres_table, database_url)
            cassandra_seconds, cassandra_bytes = load_cassandra(
                csv_path, cassandra_table, args.rows
            )
        finally:
            url = (
                make_url(database_url)
                .set(drivername="postgresql")
                .render_as_string(hide_password=False)
            )
            with psycopg.connect(url) as connection:
                connection.execute(f"DROP TABLE IF EXISTS storage_bench.{postgres_table}")
            docker(
                "exec",
                "-T",
                "cassandra",
                "cqlsh",
                "-e",
                f"DROP TABLE IF EXISTS {KEYSPACE}.{cassandra_table}",
            )

    records = [
        {
            "engine": "PostgreSQL B-tree",
            "rows": args.rows,
            "load_seconds": f"{postgres_seconds:.6f}",
            "rows_per_second": f"{args.rows / postgres_seconds:.2f}",
            "relation_bytes": postgres_bytes,
        },
        {
            "engine": "Cassandra LSM",
            "rows": args.rows,
            "load_seconds": f"{cassandra_seconds:.6f}",
            "rows_per_second": f"{args.rows / cassandra_seconds:.2f}",
            "relation_bytes": cassandra_bytes,
        },
    ]
    with output_path.open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=records[0].keys())
        writer.writeheader()
        writer.writerows(records)
    print(f"Loaded {args.rows} matching telemetry rows per engine; temporary tables were dropped.")
    print(f"Results: {output_path}")
    for record in records:
        print(
            f"{record['engine']}: {record['rows_per_second']} rows/s, "
            f"{record['relation_bytes']} bytes, {record['load_seconds']} seconds"
        )


if __name__ == "__main__":
    main()
