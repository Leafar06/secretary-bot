FROM node:24-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/tsconfig.json frontend/index.html ./
COPY frontend/public/assistant.png frontend/public/logo.svg public/
COPY frontend/src/ src/
RUN npm run build

FROM caddy:2.11.9-alpine AS web
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=frontend /build/dist/ /srv/
USER 10001:10001
EXPOSE 8080
CMD ["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM python:3.11-slim-bookworm AS dependencies
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SECRETARY_DATA_DIR=/data/app
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv sync --locked --no-dev --no-cache --no-python-downloads
ENV PATH="/app/.venv/bin:${PATH}"
RUN groupadd --gid 10001 secretary && useradd --uid 10001 --gid 10001 --no-create-home secretary \
    && install -d -m 700 -o 10001 -g 10001 /data/app

FROM dependencies AS telegram
RUN install -d -m 700 -o 10001 -g 10001 /ipc /ipc/private
COPY backend/__init__.py backend/telegram_service.py ./backend/
USER 10001:10001
CMD ["python", "-m", "backend.telegram_service"]

FROM dependencies AS app
COPY backend/*.py ./backend/
COPY scripts/auth.py ./
USER 10001:10001

FROM app AS api
ENV SECRETARY_SERVER=1 SECRETARY_API_ONLY=1
EXPOSE 8765
CMD ["python", "-m", "uvicorn", "backend.server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8765", "--no-access-log", "--no-proxy-headers"]

FROM app AS backend
COPY --from=frontend /build/dist ./frontend/dist

FROM backend AS tests
COPY backend/tests/ ./backend/tests/
COPY scripts/*.py ./scripts/
RUN python -m unittest discover -v -s backend/tests -t .

FROM backend AS runtime
ENV SECRETARY_SERVER=1
EXPOSE 8765
CMD ["python", "-m", "uvicorn", "backend.server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8765", "--no-access-log", "--no-proxy-headers"]
