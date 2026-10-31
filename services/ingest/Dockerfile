# syntax=docker/dockerfile:1
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_NO_EDITABLE=1

WORKDIR /workspace
COPY pyproject.toml uv.lock ./
COPY services ./services
COPY packages ./packages
RUN uv sync --frozen --no-dev --package scalepulse-ingest --no-editable

FROM python:3.12-slim AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/workspace/.venv/bin:$PATH"
RUN groupadd --system app && useradd --system --gid app --no-create-home app
WORKDIR /workspace/service
COPY --from=builder /workspace/.venv /workspace/.venv
COPY services/ingest/scalepulse_ingest ./scalepulse_ingest
USER app
EXPOSE 8010
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8010/health', timeout=2).status == 200 else 1)"
CMD ["uvicorn", "scalepulse_ingest.main:app", "--host", "0.0.0.0", "--port", "8010"]
