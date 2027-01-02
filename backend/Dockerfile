FROM ghcr.io/astral-sh/uv:0.8.22 AS uv
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-install-project
# CPU model stack for Linux amd64 and arm64. Keep the binary dependency set pinned.
RUN uv pip install --python /opt/venv/bin/python --only-binary :all: --no-deps \
    xgboost-cpu==3.1.3 numpy==2.3.5 scipy==1.16.3 \
    scikit-learn==1.7.2 joblib==1.5.2 threadpoolctl==3.6.0
COPY backend/app ./app
COPY backend/alembic.ini ./
COPY migrations /app/migrations
CMD ["fastapi", "dev", "--host", "0.0.0.0", "--port", "8000"]
