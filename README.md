# ScalePulse Gateway

ScalePulse is a FastAPI gateway with PostgreSQL-backed tenant, API-key, and policy management,
Redis-backed per-key rate limiting, and an asynchronous telemetry path through separate ingest and
query services.

## Features

- Exact sliding-window limits shared across workers through an atomic Redis Lua script.
- High-entropy API keys, stored as HMAC-SHA-256 digests and returned only once.
- Admin endpoints protected by a configurable bearer token.
- `429` responses include `Retry-After` and rate-limit headers; Redis failures fail closed with 503.
- `/health` is liveness-only; `/ready` checks PostgreSQL and Redis configuration/availability.
- Pure ASGI latency measurement in `x-scalepulse-latency-ms`.
- Optional best-effort telemetry emission, protobuf ingest, append-only PostgreSQL event storage,
  and a CQRS query projection. Telemetry is disabled by default.

Kafka integration is optional through the local KRaft streaming profile; Cassandra analytics persistence remains deferred.

An AWS VPC/subnet Terraform scaffold is under `infra/aws`. It has not been applied; NAT gateways are
disabled by default, and enabling cloud resources can incur charges. Review `terraform plan` and
provider/region settings before any apply.

The query service caches tenant statistics in Redis for a short configurable TTL. PostgreSQL remains
the source of truth; on cache failure the query service falls back to Postgres.

An optional single-node Kafka KRaft lab is available with `make kafka-topics`. It creates the
`telemetry.events.v2` and `telemetry.dlq.v1` topics; one broker and replication factor one are for
local learning only, not a highly available deployment.

## Quickstart

Requires [uv](https://docs.astral.sh/uv/), Docker, and OpenSSL. On first setup, copy
`.env.example` to `.env`. Run `openssl rand -hex 32` twice and put the two generated values in
`.env` as `SCALEPULSE_ADMIN_TOKEN` and `SCALEPULSE_API_KEY_PEPPER`. Keep both values private.

```sh
make install
make docker-up
make test
make lint
curl -i http://localhost:8000/ready
```

Run `make test-integration` with Redis running to verify the atomic concurrent limit behavior.

`make docker-up` applies per-service PostgreSQL migrations and starts gateway (8000), ingest (8010),
query (8020), PostgreSQL, and Redis with persistent volumes. Cassandra is optional; start it with
`make cassandra-up` and apply its schema with `make cassandra-schema`. `make docker-down` stops the
services but preserves volumes.

To enable the local Kafka broker and route ingest outbox events through Kafka, set a private
`SCALEPULSE_INGEST_TOKEN` and run `make streaming-up`. The Kafka broker/topics persist in a named
volume. This one-broker, one-partition setup is for local learning, not production HA.

To enable best-effort telemetry locally, configure a private `SCALEPULSE_INGEST_TOKEN` and set
`SCALEPULSE_TELEMETRY_ENABLED=true` in `.env`, then run `make docker-up`. Events use a bounded queue
and can be dropped during overload or process shutdown. Query aggregates are exposed by
`GET http://localhost:8020/api/v1/tenants/<TENANT_ID>/stats?start=<RFC3339>&end=<RFC3339>`.

## Provision a Key

Admin endpoints require `Authorization: Bearer $SCALEPULSE_ADMIN_TOKEN`. Create a tenant, a policy,
and a key in order. The API key secret is returned only once; save it securely.

```sh
curl -X POST http://localhost:8000/api/v1/admin/tenants \
  -H "Authorization: Bearer $SCALEPULSE_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"name":"example-tenant"}'

curl -X POST http://localhost:8000/api/v1/admin/tenants/<TENANT_ID>/policies \
  -H "Authorization: Bearer $SCALEPULSE_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"name":"standard","request_limit":100,"window_ms":60000}'

curl -X POST http://localhost:8000/api/v1/admin/tenants/<TENANT_ID>/policies/<POLICY_ID>/api-keys \
  -H "Authorization: Bearer $SCALEPULSE_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{}'
```

Send the returned secret as `X-API-Key` to `/api/v1/resource`. Limits are per key, shared through
Redis, and policies use milliseconds. Revoke a key with
`DELETE /api/v1/admin/tenants/<TENANT_ID>/api-keys/<API_KEY_ID>`.

For Locust, put the issued test key in `.env` as `SCALEPULSE_BENCH_API_KEY`; `make bench` loads it
without printing it in the command output.

Study notes and the historical Day 1 benchmark live separately in [docs](docs/README.md). The
sliding-window design, cache behavior, and trade-offs are described in
[docs/rate-limiting.md](docs/rate-limiting.md).

Architecture decisions are indexed in [docs/adr](docs/adr/README.md). The AWS network Terraform
scaffold is under `infra/aws`; it has not been applied, and optional NAT gateways incur charges.

Import the [Bruno-compatible API collection](bruno/ScalePulse.postman_collection.json) to explore
the gateway endpoints.
