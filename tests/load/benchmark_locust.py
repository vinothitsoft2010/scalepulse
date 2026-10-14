import os

from locust import between, task
from locust.contrib.fasthttp import FastHttpUser


class ScalePulseLoadTest(FastHttpUser):
    wait_time = between(0.001, 0.005)
    api_key: str | None = None

    def on_start(self) -> None:
        self.api_key = os.getenv("SCALEPULSE_BENCH_API_KEY")

    def request_headers(self) -> dict[str, str]:
        if self.api_key is None:
            return {}
        return {"X-API-Key": self.api_key}

    @task(9)
    def resource(self) -> None:
        self.client.get("/api/v1/resource", headers=self.request_headers())

    @task(1)
    def health(self) -> None:
        self.client.get("/health", headers=self.request_headers())
