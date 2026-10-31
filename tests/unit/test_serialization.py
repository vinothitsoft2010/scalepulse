import json
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from uuid import UUID

import jsonschema
from fastavro import parse_schema, schemaless_reader, schemaless_writer
from scalepulse_proto.scalepulse.v1 import telemetry_pb2 as telemetry_v1
from scalepulse_proto.scalepulse.v2 import telemetry_pb2 as telemetry_v2

ROOT = Path(__file__).resolve().parents[2]
EVENT_TIME = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
EVENT_ID = UUID("00000000-0000-0000-0000-000000000001")
TENANT_ID = UUID("00000000-0000-0000-0000-000000000002")
API_KEY_ID = UUID("00000000-0000-0000-0000-000000000003")


def load_json(path: Path) -> dict[str, object]:
    with path.open() as source:
        return json.load(source)


def json_event() -> dict[str, object]:
    return {
        "event_id": str(EVENT_ID),
        "tenant_id": str(TENANT_ID),
        "api_key_id": str(API_KEY_ID),
        "occurred_at": EVENT_TIME.isoformat(),
        "route_template": "/api/v1/resource",
        "method": "GET",
        "status_code": 200,
        "latency_microseconds": 1200,
        "request_bytes": 42,
        "response_bytes": 64,
        "outcome": "ALLOWED",
        "trace_id": "0123456789abcdef0123456789abcdef",
    }


def avro_event() -> dict[str, object]:
    return {
        "event_id": EVENT_ID.bytes,
        "tenant_id": TENANT_ID.bytes,
        "api_key_id": API_KEY_ID.bytes,
        "occurred_at": EVENT_TIME,
        "route_template": "/api/v1/resource",
        "method": "GET",
        "status_code": 200,
        "latency_microseconds": 1200,
        "request_bytes": 42,
        "response_bytes": 64,
        "outcome": "ALLOWED",
        "trace_id": bytes.fromhex("0123456789abcdef0123456789abcdef"),
    }


def protobuf_v1_event() -> telemetry_v1.TelemetryEvent:
    event = telemetry_v1.TelemetryEvent(
        event_id=EVENT_ID.bytes,
        tenant_id=TENANT_ID.bytes,
        api_key_id=API_KEY_ID.bytes,
        route_template="/api/v1/resource",
        method="GET",
        status_code=200,
        latency_microseconds=1200,
        request_bytes=42,
        response_bytes=64,
        outcome=telemetry_v1.REQUEST_OUTCOME_ALLOWED,
        trace_id=bytes.fromhex("0123456789abcdef0123456789abcdef"),
    )
    event.occurred_at.FromDatetime(EVENT_TIME)
    return event


def test_protobuf_v1_and_v2_read_each_others_messages() -> None:
    old_event = protobuf_v1_event()
    new_reader = telemetry_v2.TelemetryEvent()
    new_reader.ParseFromString(old_event.SerializeToString())
    assert new_reader.event_id == old_event.event_id
    assert new_reader.producer_version == ""

    new_reader.producer_version = "0.1.0"
    old_reader = telemetry_v1.TelemetryEvent()
    old_reader.ParseFromString(new_reader.SerializeToString())
    assert old_reader.route_template == old_event.route_template
    assert old_reader.SerializeToString()
    assert telemetry_v2.TelemetryEvent.DESCRIPTOR.fields_by_number.get(13) is None
    assert telemetry_v2.TelemetryEvent.DESCRIPTOR.fields_by_name["producer_version"].number == 14


def test_avro_v1_writer_v2_reader_defaults_new_field() -> None:
    schema_dir = ROOT / "schemas/telemetry/avro"
    writer_schema = parse_schema(load_json(schema_dir / "v1.avsc"))
    reader_schema = parse_schema(load_json(schema_dir / "v2.avsc"))
    buffer = BytesIO()
    schemaless_writer(buffer, writer_schema, avro_event())
    decoded = schemaless_reader(BytesIO(buffer.getvalue()), writer_schema, reader_schema)
    assert decoded["producer_version"] == "unknown"
    assert decoded["route_template"] == "/api/v1/resource"


def test_avro_v2_writer_v1_reader_ignores_added_field() -> None:
    schema_dir = ROOT / "schemas/telemetry/avro"
    writer_schema = parse_schema(load_json(schema_dir / "v2.avsc"))
    reader_schema = parse_schema(load_json(schema_dir / "v1.avsc"))
    event = {**avro_event(), "producer_version": "0.1.0"}
    buffer = BytesIO()
    schemaless_writer(buffer, writer_schema, event)
    decoded = schemaless_reader(BytesIO(buffer.getvalue()), writer_schema, reader_schema)
    assert decoded["route_template"] == "/api/v1/resource"
    assert "producer_version" not in decoded


def test_json_schema_additive_field_compatibility() -> None:
    schema_dir = ROOT / "schemas/telemetry/json-schema"
    v1_schema = load_json(schema_dir / "v1.schema.json")
    v2_schema = load_json(schema_dir / "v2.schema.json")
    old_event = json_event()
    new_event = {**old_event, "producer_version": "0.1.0"}

    jsonschema.validate(old_event, v1_schema)
    jsonschema.validate(old_event, v2_schema)
    jsonschema.validate(new_event, v1_schema)
    jsonschema.validate(new_event, v2_schema)
