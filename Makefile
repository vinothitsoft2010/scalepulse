.PHONY: install run run-prod run-ingest run-query test test-integration lint fmt bench storage-bench index-bench column-bench partition-bench proto proto-check serialization-bench replay redis-inspect replication-up replication-down replication-test replication-consistency kafka-up kafka-topics kafka-down streaming-up docker-up docker-down postgres-up cassandra-up redis-up rate-limit-up data-up db-migrate db-migrate-ingest db-migrate-query cassandra-schema data-init data-down data-status db-shell cassandra-shell

WORKERS ?= 4
PORT ?= 8000
USERS ?= 200
ROWS ?= 10000
TRIALS ?= 3
SPAWN_RATE ?= 50
DURATION ?= 60s
HOST ?= http://localhost:$(PORT)
NAME ?= baseline
PROCESSES ?= 4
DATABASE_URL ?= postgresql+psycopg://scalepulse:local-only-change-this@localhost:5432/scalepulse
REDIS_URL ?= redis://localhost:6379/0

install:
	uv sync --all-packages

run:
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	SCALEPULSE_DATABASE_URL="$${SCALEPULSE_DATABASE_URL:-$(DATABASE_URL)}" \
	SCALEPULSE_REDIS_URL="$${SCALEPULSE_REDIS_URL:-$(REDIS_URL)}" \
	PYTHONPATH=services/gateway:packages/scalepulse-proto/src uv run uvicorn app.main:app --reload --host 0.0.0.0 --port $(PORT)

run-prod:
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	SCALEPULSE_DATABASE_URL="$${SCALEPULSE_DATABASE_URL:-$(DATABASE_URL)}" \
	SCALEPULSE_REDIS_URL="$${SCALEPULSE_REDIS_URL:-$(REDIS_URL)}" \
	PYTHONPATH=services/gateway:packages/scalepulse-proto/src uv run uvicorn app.main:app --host 0.0.0.0 --port $(PORT) --workers $(WORKERS) --no-access-log

run-ingest:
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	PYTHONPATH=services/ingest:packages/scalepulse-proto/src uv run uvicorn scalepulse_ingest.main:app --host 0.0.0.0 --port 8010

run-query:
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	PYTHONPATH=services/query:packages/scalepulse-proto/src uv run uvicorn scalepulse_query.main:app --host 0.0.0.0 --port 8020

test:
	uv run pytest

test-integration:
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; uv run pytest tests/integration

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff check --fix .
	uv run ruff format .

bench:
	mkdir -p benchmarks/results
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	uv run locust -f tests/load/benchmark_locust.py --headless --processes $(PROCESSES) \
		-u $(USERS) -r $(SPAWN_RATE) -t $(DURATION) --host $(HOST) \
		--csv benchmarks/results/$(NAME)

storage-bench: postgres-up cassandra-schema
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	SCALEPULSE_DATABASE_URL="$${SCALEPULSE_DATABASE_URL:-$(DATABASE_URL)}" \
	uv run python scripts/storage_engine_bench.py --rows $(ROWS)

index-bench: postgres-up
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	SCALEPULSE_DATABASE_URL="$${SCALEPULSE_DATABASE_URL:-$(DATABASE_URL)}" \
	uv run python scripts/index_bench.py --rows $(ROWS) --trials $(TRIALS)

column-bench: postgres-up
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	SCALEPULSE_DATABASE_URL="$${SCALEPULSE_DATABASE_URL:-$(DATABASE_URL)}" \
	uv run python scripts/row_column_bench.py --rows $(ROWS)

partition-bench: postgres-up
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	SCALEPULSE_DATABASE_URL="$${SCALEPULSE_DATABASE_URL:-$(DATABASE_URL)}" \
	uv run python scripts/partitioning_lab.py --rows $(ROWS)

PROTO_FILES = proto/scalepulse/v1/telemetry.proto proto/scalepulse/v2/telemetry.proto

proto:
	mkdir -p packages/scalepulse-proto/src/scalepulse_proto
	uv run python -m grpc_tools.protoc -I proto --python_out=packages/scalepulse-proto/src/scalepulse_proto $(PROTO_FILES)
	touch packages/scalepulse-proto/src/scalepulse_proto/scalepulse/__init__.py \
		packages/scalepulse-proto/src/scalepulse_proto/scalepulse/v1/__init__.py \
		packages/scalepulse-proto/src/scalepulse_proto/scalepulse/v2/__init__.py

proto-check:
	@tmp=$$(mktemp -d); trap 'rm -rf "$$tmp"' EXIT; \
	uv run python -m grpc_tools.protoc -I proto --python_out="$$tmp" $(PROTO_FILES); \
	diff -u packages/scalepulse-proto/src/scalepulse_proto/scalepulse/v1/telemetry_pb2.py "$$tmp/scalepulse/v1/telemetry_pb2.py"; \
	diff -u packages/scalepulse-proto/src/scalepulse_proto/scalepulse/v2/telemetry_pb2.py "$$tmp/scalepulse/v2/telemetry_pb2.py"

serialization-bench: proto-check
	uv run python -m scripts.serialization_bench --rows $(ROWS)

replication-up:
	docker compose --profile replication up -d --wait postgres-primary postgres-replica
	docker compose --profile replication run --rm replication-setup

replication-down:
	docker compose --profile replication stop postgres-primary postgres-replica

replication-test: replication-up
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	SCALEPULSE_REPLICATION_POSTGRES_PASSWORD="$${SCALEPULSE_REPLICATION_POSTGRES_PASSWORD:-replication-local-postgres}" \
	PYTHONPATH=. uv run python scripts/replication/replication_lab.py

replication-consistency: replication-up
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	SCALEPULSE_REPLICATION_POSTGRES_PASSWORD="$${SCALEPULSE_REPLICATION_POSTGRES_PASSWORD:-replication-local-postgres}" \
	PYTHONPATH=. uv run python scripts/replication/replication_consistency_lab.py

kafka-up:
	docker compose --profile streaming up -d --wait kafka

kafka-topics: kafka-up
	docker compose --profile streaming run --rm kafka-topics

kafka-down:
	docker compose --profile streaming stop kafka

streaming-up: db-migrate db-migrate-ingest db-migrate-query kafka-topics
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	SCALEPULSE_KAFKA_BOOTSTRAP_SERVERS=kafka:9092 \
	docker compose --profile data --profile streaming up --build -d --wait gateway ingest query postgres redis kafka

replay:
	@token_override="$${SCALEPULSE_INGEST_TOKEN:-}"; \
	set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	if [ -n "$$token_override" ]; then SCALEPULSE_INGEST_TOKEN="$$token_override"; fi; \
	set -e; trap 'docker compose start query >/dev/null' EXIT; \
	docker compose stop query; \
	SCALEPULSE_DATABASE_URL="$${SCALEPULSE_DATABASE_URL:-$(DATABASE_URL)}" \
	SCALEPULSE_INGEST_URL="$${SCALEPULSE_INGEST_URL:-http://localhost:8010}" \
	PYTHONPATH=services/query:packages/scalepulse-proto/src \
	uv run python scripts/replay_projection.py

docker-up:
	$(MAKE) rate-limit-up

docker-down:
	docker compose --profile data --profile rate-limit down

redis-up:
	docker compose up -d --wait redis

redis-inspect: redis-up
	@set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	uv run python scripts/redis_inspect.py --max-keys 10000

rate-limit-up: db-migrate db-migrate-ingest db-migrate-query
	docker compose --profile data up --build -d --wait gateway ingest query postgres redis

postgres-up:
	docker compose --profile data up -d --wait postgres

cassandra-up:
	docker compose --profile data up -d --wait cassandra

data-up:
	docker compose --profile data up -d --wait postgres cassandra

db-migrate: postgres-up
	set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	SCALEPULSE_DATABASE_URL="$${SCALEPULSE_DATABASE_URL:-$(DATABASE_URL)}" uv run alembic upgrade head

db-migrate-ingest: postgres-up
	set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	SCALEPULSE_DATABASE_URL="$${SCALEPULSE_DATABASE_URL:-$(DATABASE_URL)}" uv run alembic -c services/ingest/alembic.ini upgrade head

db-migrate-query: postgres-up
	set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	SCALEPULSE_DATABASE_URL="$${SCALEPULSE_DATABASE_URL:-$(DATABASE_URL)}" uv run alembic -c services/query/alembic.ini upgrade head

cassandra-schema: cassandra-up
	docker compose --profile data run --rm cassandra-schema

data-init:
	$(MAKE) db-migrate
	$(MAKE) cassandra-schema

data-down:
	docker compose --profile data --profile rate-limit stop postgres cassandra redis

data-status:
	docker compose --profile data --profile rate-limit ps

db-shell:
	set -a; if [ -f .env ]; then . ./.env; fi; set +a; \
	docker compose --profile data exec postgres psql -U "$${POSTGRES_USER:-scalepulse}" -d "$${POSTGRES_DB:-scalepulse}"

cassandra-shell:
	docker compose --profile data exec cassandra cqlsh
