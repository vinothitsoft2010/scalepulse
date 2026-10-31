import argparse
import csv
import os
import tempfile
import uuid
from pathlib import Path
from time import perf_counter

import duckdb
import psycopg
from storage_engine_bench import COLUMNS, make_csv

AGGREGATE_SQL = """
SELECT route_template,
       date_trunc('minute', occurred_at) AS minute,
       count(*) AS requests,
       avg(latency_microseconds) AS avg_latency_us,
       sum(request_bytes + response_bytes) AS total_bytes
FROM {source}
GROUP BY route_template, minute
"""


def benchmark_postgres(
    csv_path: Path, rows: int, table: str, database_url: str
) -> dict[str, object]:
    with psycopg.connect(database_url.replace("+psycopg", "")) as connection:
        connection.execute(
            f"CREATE TEMP TABLE {table} ("
            "tenant_id uuid, bucket_start timestamptz, shard smallint, occurred_at timestamptz, "
            "event_id uuid, route_template text, method text, status_code smallint, "
            "latency_microseconds bigint, request_bytes bigint, "
            "response_bytes bigint, outcome text)"
        )
        with connection.cursor() as cursor, csv_path.open() as source:
            with cursor.copy(
                f"COPY {table} ({', '.join(COLUMNS)}) FROM STDIN WITH (FORMAT CSV, HEADER TRUE)"
            ) as copy:
                for chunk in source:
                    copy.write(chunk)
        size = connection.execute(
            "SELECT pg_total_relation_size(%s::regclass)", (f"pg_temp.{table}",)
        ).fetchone()[0]
        started = perf_counter()
        groups = connection.execute(AGGREGATE_SQL.format(source=table)).fetchall()
        elapsed = perf_counter() - started
        scanned = sum(group[2] for group in groups)
    if scanned != rows:
        raise RuntimeError(f"PostgreSQL aggregated {scanned} rows; expected {rows}")
    return {
        "engine": "PostgreSQL row table",
        "scan_seconds": elapsed,
        "rows_per_second": rows / elapsed,
        "groups_returned": len(groups),
        "storage_bytes": size,
    }


def benchmark_duckdb(csv_path: Path, parquet_path: Path, rows: int) -> dict[str, object]:
    connection = duckdb.connect()
    source_path = str(csv_path).replace("'", "''")
    destination_path = str(parquet_path).replace("'", "''")
    connection.execute(
        f"COPY (SELECT * FROM read_csv_auto('{source_path}', header=true)) "
        f"TO '{destination_path}' (FORMAT PARQUET)"
    )
    started = perf_counter()
    parquet_source = f"read_parquet('{destination_path}')"
    groups = connection.execute(AGGREGATE_SQL.format(source=parquet_source)).fetchall()
    elapsed = perf_counter() - started
    scanned = sum(group[2] for group in groups)
    connection.close()
    if scanned != rows:
        raise RuntimeError(f"DuckDB aggregated {scanned} rows; expected {rows}")
    return {
        "engine": "DuckDB Parquet columnar",
        "scan_seconds": elapsed,
        "rows_per_second": rows / elapsed,
        "groups_returned": len(groups),
        "storage_bytes": parquet_path.stat().st_size,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compare a PostgreSQL row scan with a DuckDB Parquet scan."
    )
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.rows < 1:
        parser.error("--rows must be positive")
    database_url = os.environ.get("SCALEPULSE_DATABASE_URL")
    if not database_url:
        parser.error("SCALEPULSE_DATABASE_URL must be set in the environment or .env")

    run_id = uuid.uuid4().hex[:8]
    table = f"analytics_bench_{run_id}"
    output_path = args.output or Path("benchmarks/results") / f"row-column-{run_id}.csv"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scalepulse-row-column-") as temp_dir:
        csv_path = Path(temp_dir) / "telemetry.csv"
        parquet_path = Path(temp_dir) / "telemetry.parquet"
        make_csv(csv_path, args.rows, uuid.uuid4())
        records = [
            benchmark_postgres(csv_path, args.rows, table, database_url),
            benchmark_duckdb(csv_path, parquet_path, args.rows),
        ]

    with output_path.open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=records[0].keys())
        writer.writeheader()
        writer.writerows(records)
    print(f"Results: {output_path}")
    for record in records:
        print(
            f"{record['engine']}: {record['rows_per_second']:.0f} rows/s, "
            f"{record['scan_seconds']:.6f}s, {record['storage_bytes']} bytes"
        )


if __name__ == "__main__":
    main()
