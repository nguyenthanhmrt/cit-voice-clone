# syntax=docker/dockerfile:1.7
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    NUMBA_CACHE_DIR=/tmp/numba_cache \
    HOST=0.0.0.0 \
    PORT=7860 \
    HF_HOME=/app/models/hf_cache \
    CIT_CLONE_DATA_DIR=/app/data

WORKDIR /app

COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project

COPY src ./src
COPY app ./app
COPY web ./web
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen

RUN mkdir -p /app/models/hf_cache /app/data \
    && chmod -R a+rX /app \
    && chmod -R 777 /app/models /app/data

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=10m --retries=3 \
    CMD python -c "import json, os, urllib.request; s = json.load(urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '7860') + '/health', timeout=4)); raise SystemExit(s['status'] != 'ok')"

CMD ["sh", "-c", "exec python -m app.server"]
