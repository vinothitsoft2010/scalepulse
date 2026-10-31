import argparse
import csv
import hashlib
import json
import os
import statistics
import uuid
from pathlib import Path
from time import perf_counter

import psycopg

INDEX_SQL = "CREATE INDEX ON {table} (tenant_id ASC, created_at DESC, policy_id ASC)"
CREATE_TABLE_SQL = """
CREATE TEMP TABLE {table} (
    policy_id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    name text NOT NULL,
    request_limit bigint NOT NULL,
    window_ms integer NOT NULL,
    enabled boolean NOT NULL,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL
)
"""
INSERT_ROWS_SQL = """
INSERT INTO {table} (
    policy_id, tenant_id, name, request_limit, window_ms, enabled, created_at, updated_at
)
SELECT
    md5('policy-' || g::text)::uuid,
    md5('tenant-' || ((g - 1) %% 1000)::text)::uuid,
    'policy-' || g::text,
    100 + (g %% 10000),
    60000,
    true,
    now() - (g %% 86400) * interval '1 second',
    now()
FROM generate_series(1, %s) AS g
"""
POLICY_QUERY = """
SELECT policy_id, tenant_id, name, request_limit, window_ms, enabled, created_at, updated_at
FROM {table}
WHERE tenant_id = %s
ORDER BY created_at DESC, policy_id ASC
LIMIT 50
"""


def explain(connection: psycopg.Connection, table: str, tenant_id: uuid.UUID) -> dict[str, object]:
    result = connection.execute(
        f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {POLICY_QUERY.format(table=table)}",
        (tenant_id,),
    ).fetchone()[0]
    if isinstance(result, str):
        result = json.loads(result)
    plan = result[0]
    root = plan["Plan"]
    nodes: list[str] = []
    pending = [root]
    while pending:
        node = pending.pop()
        nodes.append(str(node["Node Type"]))
        pending.extend(node.get("Plans", []))
    return {
        "execution_ms": plan["Execution Time"],
        "plan_nodes": " -> ".join(nodes),
        "shared_hit_blocks": root.get("Shared Hit Blocks", 0),
        "shared_read_blocks": root.get("Shared Read Blocks", 0),
    }


def run_write_trials(
    connection: psycopg.Connection, rows: int, trials: int
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for trial in range(1, trials + 1):
        tables = {"without_index": f"write_no_idx_{trial}", "with_index": f"write_idx_{trial}"}
        for table in tables.values():
            connection.execute(CREATE_TABLE_SQL.format(table=table))
        connection.execute(INDEX_SQL.format(table=tables["with_index"]))

        for label, table in tables.items():
            started = perf_counter()
            connection.execute(INSERT_ROWS_SQL.format(table=table), (rows,))
            elapsed = perf_counter() - started
            records.append(
                {
                    "measurement": "insert",
                    "variant": label,
                    "trial": trial,
                    "rows": rows,
                    "seconds": elapsed,
                    "rows_per_second": rows / elapsed,
                    "plan_nodes": "",
                    "execution_ms": "",
                    "shared_hit_blocks": "",
                    "shared_read_blocks": "",
                }
            )
        for table in tables.values():
            connection.execute(f"DROP TABLE {table}")
    return records


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Measure policy query plans and composite-index write cost."
    )
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.rows < 1 or args.trials < 1:
        parser.error("--rows and --trials must be positive")
    database_url = os.environ.get("SCALEPULSE_DATABASE_URL")
    if not database_url:
        parser.error("SCALEPULSE_DATABASE_URL must be set in the environment or .env")

    run_id = uuid.uuid4().hex[:8]
    query_table = f"policies_query_{run_id}"
    tenant_id = uuid.UUID(hex=hashlib.md5(b"tenant-42").hexdigest())
    output_path = args.output or Path("benchmarks/results") / f"indexes-{run_id}.csv"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, object]] = []

    with psycopg.connect(database_url.replace("+psycopg", "")) as connection:
        connection.execute(CREATE_TABLE_SQL.format(table=query_table))
        connection.execute(INSERT_ROWS_SQL.format(table=query_table), (args.rows,))
        connection.execute(f"ANALYZE {query_table}")
        before = explain(connection, query_table, tenant_id)
        records.append(
            {
                "measurement": "query",
                "variant": "before_index",
                "trial": 1,
                "rows": args.rows,
                "seconds": "",
                "rows_per_second": "",
                **before,
            }
        )
        connection.execute(INDEX_SQL.format(table=query_table))
        connection.execute(f"ANALYZE {query_table}")
        after = explain(connection, query_table, tenant_id)
        records.append(
            {
                "measurement": "query",
                "variant": "after_index",
                "trial": 1,
                "rows": args.rows,
                "seconds": "",
                "rows_per_second": "",
                **after,
            }
        )
        connection.execute(f"DROP TABLE {query_table}")
        records.extend(run_write_trials(connection, args.rows, args.trials))

    with output_path.open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=records[0].keys())
        writer.writeheader()
        writer.writerows(records)

    write_rows = [record for record in records if record["measurement"] == "insert"]
    no_index = statistics.median(
        float(record["rows_per_second"])
        for record in write_rows
        if record["variant"] == "without_index"
    )
    with_index = statistics.median(
        float(record["rows_per_second"])
        for record in write_rows
        if record["variant"] == "with_index"
    )
    print(f"Results: {output_path}")
    print(f"Query plan before: {before['plan_nodes']} ({before['execution_ms']:.3f} ms)")
    print(f"Query plan after:  {after['plan_nodes']} ({after['execution_ms']:.3f} ms)")
    print(f"Median insert rate without index: {no_index:.0f} rows/s")
    print(f"Median insert rate with index:    {with_index:.0f} rows/s")


if __name__ == "__main__":
    main()
