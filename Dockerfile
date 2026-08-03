# syntax=docker/dockerfile:1

# ---- builder -------------------------------------------------------------
# Resolves and installs dependencies into a self-contained /app/.venv.
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app

# Dependency layer: only pyproject/lock, so editing source doesn't reinstall the world.
COPY pyproject.toml uv.lock* ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --all-groups --no-install-project

# ---- dev -----------------------------------------------------------------
# What docker-compose runs. Source is bind-mounted over /app/src, so the image
# only needs the venv and the entry points.
FROM python:3.12-slim AS dev

RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /usr/local/bin/uv /usr/local/bin/uv
COPY --from=builder /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY . .

CMD ["python", "-c", "import agent_kernel; print(agent_kernel.__name__, 'ok')"]

# ---- runtime -------------------------------------------------------------
# Slim, non-root, no dev tooling. Used by CI's image build and by deploys.
FROM python:3.12-slim AS runtime

COPY --from=builder /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY src ./src
COPY migrations ./migrations

RUN useradd --create-home --uid 10001 kernel && chown -R kernel:kernel /app
USER kernel

CMD ["python", "-m", "agent_kernel.store.migrate", "--help"]
