# One image for both services (the gateway and Cartly); docker-compose.yml picks the command.
# Keys are never copied in: .env is excluded by .dockerignore and passed at runtime instead.
FROM python:3.12.15-slim

# uv, the same version the project is developed with, from its official image.
COPY --from=ghcr.io/astral-sh/uv:0.12.23 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /srv

# Dependencies first (cached layer): exactly the pinned versions in uv.lock, no dev tools.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY gateway/ gateway/
COPY app/ app/
COPY providers.toml ./

# Run as an unprivileged user; Cartly's data lives in a volume at /data.
RUN useradd --create-home --uid 10001 cartly && mkdir -p /data && chown cartly /data
USER cartly

EXPOSE 8000 8001
