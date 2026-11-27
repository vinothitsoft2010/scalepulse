import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from google.protobuf.message import DecodeError
from scalepulse_proto.scalepulse.v2 import telemetry_pb2
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from scalepulse_ingest.store import InvalidTelemetryEvent, append_batch, read_feed

router = APIRouter(prefix="/internal/v1", tags=["internal-ingest"])
MAX_BATCH_EVENTS = 500
MAX_BODY_BYTES = 2_000_000


async def require_ingest_token(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    expected = request.app.state.internal_token
    if not expected:
        raise HTTPException(status_code=503, detail="ingest_auth_not_configured")
    scheme, separator, supplied = (authorization or "").partition(" ")
    if not separator or scheme.lower() != "bearer" or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="invalid_internal_token")


def get_engine(request: Request) -> AsyncEngine:
    engine = request.app.state.database_engine
    if engine is None:
        raise HTTPException(status_code=503, detail="database_not_configured")
    return engine


@router.post("/events", dependencies=[Depends(require_ingest_token)])
async def append_events(request: Request) -> dict[str, int]:
    if request.headers.get("content-type", "").split(";", 1)[0].strip() != "application/x-protobuf":
        raise HTTPException(status_code=415, detail="content_type_must_be_application_x_protobuf")
    body = await request.body()
    if not body or len(body) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="invalid_batch_size")

    batch = telemetry_pb2.TelemetryBatch()
    try:
        batch.ParseFromString(body)
    except DecodeError as error:
        raise HTTPException(status_code=400, detail="invalid_protobuf_batch") from error
    if not batch.events or len(batch.events) > MAX_BATCH_EVENTS:
        raise HTTPException(status_code=422, detail="batch_event_count_out_of_range")

    try:
        return await append_batch(
            get_engine(request),
            list(batch.events),
            publish_to_kafka=request.app.state.kafka_enabled,
        )
    except InvalidTelemetryEvent as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except SQLAlchemyError as error:
        raise HTTPException(status_code=503, detail="event_store_unavailable") from error


@router.get("/events", dependencies=[Depends(require_ingest_token)])
async def get_event_feed(
    request: Request,
    after_position: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> dict[str, object]:
    try:
        rows = await read_feed(get_engine(request), after_position, limit)
    except SQLAlchemyError as error:
        raise HTTPException(status_code=503, detail="event_store_unavailable") from error
    next_position = rows[-1]["global_position"] if rows else after_position
    return {"events": rows, "next_position": next_position}
