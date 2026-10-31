import time
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.telemetry import TelemetryEmitter, make_telemetry_event


class TelemetryMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        state: dict[str, Any] = scope.setdefault("state", {})
        start_ns = time.perf_counter_ns()
        request_bytes = 0
        response_bytes = 0
        status_code = 500

        async def receive_wrapper() -> Message:
            nonlocal request_bytes
            message = await receive()
            if message["type"] == "http.request":
                request_bytes += len(message.get("body", b""))
            return message

        async def send_wrapper(message: Message) -> None:
            nonlocal response_bytes, status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            elif message["type"] == "http.response.body":
                response_bytes += len(message.get("body", b""))
                if not message.get("more_body", False):
                    application = scope.get("app")
                    emitter: TelemetryEmitter | None = getattr(
                        getattr(application, "state", None), "telemetry_emitter", None
                    )
                    tenant_id = state.get("tenant_id")
                    api_key_id = state.get("api_key_id")
                    if emitter is not None and tenant_id and api_key_id:
                        route = scope.get("route")
                        route_template = state.get("route_template") or getattr(
                            route, "path_format", scope.get("path", "")
                        )
                        event = make_telemetry_event(
                            tenant_id=tenant_id,
                            api_key_id=api_key_id,
                            route_template=route_template,
                            method=scope.get("method", "GET"),
                            status_code=status_code,
                            latency_microseconds=(time.perf_counter_ns() - start_ns) // 1000,
                            request_bytes=request_bytes,
                            response_bytes=response_bytes,
                        )
                        emitter.offer(event)
            await send(message)

        await self.app(scope, receive_wrapper, send_wrapper)
