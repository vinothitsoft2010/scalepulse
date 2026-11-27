import asyncio
import logging
from secrets import token_bytes
from uuid import UUID

import httpx
from scalepulse_proto.scalepulse.v2 import telemetry_pb2

from app.core.circuit_breaker import CircuitBreaker

logger = logging.getLogger(__name__)


class TelemetryEmitter:
    def __init__(
        self,
        ingest_url: str,
        token: str,
        queue_size: int = 4096,
        batch_size: int = 200,
        flush_interval_ms: int = 100,
        circuit_failure_threshold: int = 5,
        circuit_reset_timeout_seconds: float = 10,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.ingest_url = ingest_url.rstrip("/")
        self.token = token
        self.queue: asyncio.Queue[telemetry_pb2.TelemetryEvent] = asyncio.Queue(maxsize=queue_size)
        self.batch_size = batch_size
        self.flush_interval = flush_interval_ms / 1000
        self.dropped_events = 0
        self.circuit = CircuitBreaker(
            failure_threshold=circuit_failure_threshold,
            reset_timeout_seconds=circuit_reset_timeout_seconds,
        )
        self._client = httpx.AsyncClient(timeout=2, transport=transport)

    def offer(self, event: telemetry_pb2.TelemetryEvent) -> bool:
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            self.dropped_events += 1
            return False
        return True

    async def run(self) -> None:
        while True:
            first = await self.queue.get()
            batch = [first]
            deadline = asyncio.get_running_loop().time() + self.flush_interval
            while len(batch) < self.batch_size:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                try:
                    batch.append(await asyncio.wait_for(self.queue.get(), remaining))
                except TimeoutError:
                    break
            if not self.circuit.allow_request():
                self.dropped_events += len(batch)
                logger.warning("telemetry circuit open; dropped=%d", len(batch))
                for _ in batch:
                    self.queue.task_done()
                continue
            try:
                envelope = telemetry_pb2.TelemetryBatch(events=batch)
                response = await self._client.post(
                    f"{self.ingest_url}/internal/v1/events",
                    content=envelope.SerializeToString(),
                    headers={
                        "Authorization": f"Bearer {self.token}",
                        "Content-Type": "application/x-protobuf",
                    },
                )
                response.raise_for_status()
                self.circuit.record_success()
            except asyncio.CancelledError:
                raise
            except httpx.HTTPError:
                self.circuit.record_failure()
                self.dropped_events += len(batch)
                logger.warning("telemetry batch delivery failed; dropped=%d", len(batch))
            finally:
                for _ in batch:
                    self.queue.task_done()

    async def close(self, worker: asyncio.Task[None]) -> None:
        try:
            await asyncio.wait_for(self.queue.join(), timeout=1)
        except TimeoutError:
            logger.warning("telemetry shutdown timed out; queued=%d", self.queue.qsize())
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass
        await self._client.aclose()


def make_telemetry_event(
    tenant_id: str,
    api_key_id: str,
    route_template: str,
    method: str,
    status_code: int,
    latency_microseconds: int,
    request_bytes: int,
    response_bytes: int,
) -> telemetry_pb2.TelemetryEvent:
    outcome = (
        telemetry_pb2.REQUEST_OUTCOME_RATE_LIMITED
        if status_code == 429
        else telemetry_pb2.REQUEST_OUTCOME_UPSTREAM_ERROR
        if status_code >= 500
        else telemetry_pb2.REQUEST_OUTCOME_ALLOWED
    )
    event = telemetry_pb2.TelemetryEvent(
        event_id=token_bytes(16),
        tenant_id=UUID(tenant_id).bytes,
        api_key_id=UUID(api_key_id).bytes,
        route_template=route_template,
        method=method,
        status_code=status_code,
        latency_microseconds=max(0, latency_microseconds),
        request_bytes=request_bytes,
        response_bytes=response_bytes,
        outcome=outcome,
    )
    event.occurred_at.GetCurrentTime()
    return event
