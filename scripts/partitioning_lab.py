import argparse
import csv
import json
import os
import uuid
from pathlib import Path
from time import perf_counter

import psycopg

RANGE_QUERY = "SELECT count(*) FROM {table} WHERE tenant_no >= %s AND tenant_no < %s"
POINT_QUERY = "SELECT count(*) FROM {table} WHERE tenant_no = %s"


def explain(
    connection: psycopg.Connection, query: str, params: tuple[int, ...]
) -> dict[str, object]:
    raw = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {query}", params).fetchone()[
        0
    ]
    if isinstance(raw, str):
        raw = json.loads(raw)
    plan = raw[0]
    nodes: list[str] = []
    pending = [plan["Plan"]]
    while pending:
        node = pending.pop()
        nodes.append(str(node["Node Type"]))
        pending.extend(node.get("Plans", []))
    return {
        "execution_ms": plan["Execution Time"],
        "plan_nodes": " -> ".join(nodes),
        "shared_hit_blocks": plan["Plan"].get("Shared Hit Blocks", 0),
        "shared_read_blocks": plan["Plan"].get("Shared Read Blocks", 0),
    }


def partition_counts(connection: psycopg.Connection, table: str) -> dict[str, int]:
    rows = connection.execute(
        f"SELECT tableoid::regclass::text, count(*) FROM {table} GROUP BY tableoid ORDER BY 1"
    ).fetchall()
    return {str(name): int(count) for name, count in rows}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compare range and hash table partition pruning locally."
    )
    parser.add_argument("--rows", type=int, default=1_000_000)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.rows < 1:
        parser.error("--rows must be positive")
    database_url = os.environ.get("SCALEPULSE_DATABASE_URL")
    if not database_url:
        parser.error("SCALEPULSE_DATABASE_URL must be set in the environment or .env")

    range_table = f"events_range_{uuid.uuid4().hex[:8]}"
    hash_table = f"events_hash_{uuid.uuid4().hex[:8]}"
    output_path = args.output or Path("benchmarks/results") / (
        f"partitioning-{uuid.uuid4().hex[:8]}.csv"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, object]] = []

    with psycopg.connect(database_url.replace("+psycopg", "")) as connection:
        connection.execute(
            f"CREATE TEMP TABLE {range_table} (tenant_no integer, event_id bigint, payload text, "
            "PRIMARY KEY (tenant_no, event_id)) PARTITION BY RANGE (tenant_no)"
        )
        connection.execute(
            f"CREATE TEMP TABLE {hash_table} (tenant_no integer, event_id bigint, payload text, "
            "PRIMARY KEY (tenant_no, event_id)) PARTITION BY HASH (tenant_no)"
        )
        for part in range(4):
            low = part * 250
            high = (part + 1) * 250
            connection.execute(
                f"CREATE TEMP TABLE {range_table}_p{part} PARTITION OF {range_table} "
                f"FOR VALUES FROM ({low}) TO ({high})"
            )
            connection.execute(
                f"CREATE TEMP TABLE {hash_table}_p{part} PARTITION OF {hash_table} "
                f"FOR VALUES WITH (MODULUS 4, REMAINDER {part})"
            )

        for table in (range_table, hash_table):
            started = perf_counter()
            connection.execute(
                f"INSERT INTO {table} (tenant_no, event_id, payload) "
                "SELECT (g - 1) %% 1000, g, repeat('x', 32) FROM generate_series(1, %s) AS g",
                (args.rows,),
            )
            elapsed = perf_counter() - started
            connection.execute(f"ANALYZE {table}")
            records.append(
                {
                    "measurement": "insert",
                    "layout": "range" if table == range_table else "hash",
                    "rows": args.rows,
                    "seconds": f"{elapsed:.6f}",
                    "rows_per_second": f"{args.rows / elapsed:.2f}",
                    "query": "",
                    "plan_nodes": "",
                    "execution_ms": "",
                    "partition_counts": json.dumps(partition_counts(connection, table)),
                }
            )

        for label, table in (("range", range_table), ("hash", hash_table)):
            for query_name, query, params in (
                ("point tenant", POINT_QUERY.format(table=table), (42,)),
                ("tenant range", RANGE_QUERY.format(table=table), (40, 60)),
            ):
                plan = explain(connection, query, params)
                records.append(
                    {
                        "measurement": "query",
                        "layout": label,
                        "rows": args.rows,
                        "seconds": "",
                        "rows_per_second": "",
                        "query": query_name,
                        "plan_nodes": plan["plan_nodes"],
                        "execution_ms": f"{plan['execution_ms']:.6f}",
                        "partition_counts": "",
                    }
                )

    with output_path.open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=records[0].keys())
        writer.writeheader()
        writer.writerows(records)
    print(f"Results: {output_path}")
    for record in records:
        if record["measurement"] == "query":
            print(
                f"{record['layout']} {record['query']}: "
                f"{record['plan_nodes']} ({record['execution_ms']} ms)"
            )


if __name__ == "__main__":
    main()
