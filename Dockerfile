FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    # The venv lives outside /app so the dev bind-mount (.:/app) never hides it,
    # and a Windows .venv on the host is never used inside Linux.
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# Install dependencies first (cached layer), then copy the code.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-install-project

COPY . .

# Attachments folder (STORAGE_LOCAL_PATH); mount a volume here in production.
RUN mkdir -p /data/attachments

EXPOSE 8000
# Migrations, then seed (idempotent: permissions, default roles, on_seed data), then the API.
CMD ["sh", "-c", "alembic upgrade head && python -m crm_core.cli seed && uvicorn crm_core.main:app --host 0.0.0.0 --port 8000"]
