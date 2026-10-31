import argparse
import csv
import json
import uuid
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path

from fastavro import parse_schema, schemaless_writer
from scalepulse_proto.scalepulse.v1 import telemetry_pb2

ROOT = Path(__file__).resolve().parents[1]
EVENT_TIME = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
API_KEY_ID = uuid.UUID("00000000-0000-0000-0000-000000000003")
TRACE_ID = bytes.fromhex("0123456789abcdef0123456789abcdef")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compare protobuf, Avro, and JSON telemetry sizes."
    )
    parser.add_argument("--rows", type=int, default=1000)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.rows < 1:
        parser.error("--rows must be positive")

    avro_schema_path = ROOT / "schemas/telemetry/avro/v1.avsc"
    with avro_schema_path.open() as source:
        avro_schema = parse_schema(json.load(source))

    protobuf_size = 0
    avro_size = 0
    json_size = 0
    for number in range(args.rows):
        event_id = uuid.UUID(int=number + 1)
        occurred_at = EVENT_TIME + timedelta(microseconds=number)
        protobuf_event = telemetry_pb2.TelemetryEvent(
            event_id=event_id.bytes,
            tenant_id=TENANT_ID.bytes,
            api_key_id=API_KEY_ID.bytes,
            route_template="/api/v1/resource",
            method="GET",
            status_code=200,
            latency_microseconds=1200 + number % 1000,
            request_bytes=42,
            response_bytes=64,
            outcome=telemetry_pb2.REQUEST_OUTCOME_ALLOWED,
            trace_id=TRACE_ID,
        )
        protobuf_event.occurred_at.FromDatetime(occurred_at)
        protobuf_size += len(protobuf_event.SerializeToString())

        avro_record = {
            "event_id": event_id.bytes,
            "tenant_id": TENANT_ID.bytes,
            "api_key_id": API_KEY_ID.bytes,
            "occurred_at": occurred_at,
            "route_template": "/api/v1/resource",
            "method": "GET",
            "status_code": 200,
            "latency_microseconds": 1200 + number % 1000,
            "request_bytes": 42,
            "response_bytes": 64,
            "outcome": "ALLOWED",
            "trace_id": TRACE_ID,
        }
        avro_buffer = BytesIO()
        schemaless_writer(avro_buffer, avro_schema, avro_record)
        avro_size += len(avro_buffer.getvalue())

        json_record = {
            "event_id": str(event_id),
            "tenant_id": str(TENANT_ID),
            "api_key_id": str(API_KEY_ID),
            "occurred_at": occurred_at.isoformat(),
            "route_template": "/api/v1/resource",
            "method": "GET",
            "status_code": 200,
            "latency_microseconds": 1200 + number % 1000,
            "request_bytes": 42,
            "response_bytes": 64,
            "outcome": "ALLOWED",
            "trace_id": TRACE_ID.hex(),
        }
        json_size += len(json.dumps(json_record, separators=(",", ":")).encode())

    results = [
        {"format": "Protocol Buffers", "events": args.rows, "total_bytes": protobuf_size},
        {"format": "Avro binary", "events": args.rows, "total_bytes": avro_size},
        {"format": "JSON", "events": args.rows, "total_bytes": json_size},
    ]
    output_path = args.output or Path("benchmarks/results") / "serialization-sizes.csv"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=results[0].keys())
        writer.writeheader()
        writer.writerows(results)
    print(f"Results: {output_path}")
    for result in results:
        print(
            f"{result['format']}: {result['total_bytes']} bytes total, "
            f"{result['total_bytes'] / args.rows:.1f} bytes/event"
        )


if __name__ == "__main__":
    main()
