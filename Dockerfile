FROM node:24-bookworm-slim AS frontend
WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY tsconfig.json index.html ./
COPY public/ public/
COPY src/ src/
RUN npm run build

FROM python:3.11-slim-bookworm AS backend
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SECRETARY_DATA_DIR=/data/app
WORKDIR /app
COPY requirements.txt .
RUN pip install --disable-pip-version-check --no-cache-dir -r requirements.txt
RUN groupadd --gid 10001 secretary && useradd --uid 10001 --gid 10001 --no-create-home secretary \
    && install -d -m 700 -o 10001 -g 10001 /data/app
COPY auth.py bot.py storage.py server.py providers.py presets.py dashboard.py administrator.py alerts.py docker_actions.py finance.py ./
COPY operations.py ./
USER 10001:10001

FROM backend AS tests
COPY --from=frontend /build/dist ./dist
COPY test_app.py test_operations.py host_agent.py monitor.py docker_agent.py .
RUN python -m unittest -v

FROM backend AS runtime
ENV SECRETARY_SERVER=1
COPY --from=frontend /build/dist ./dist
EXPOSE 8765
CMD ["python", "-m", "uvicorn", "server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8765", "--no-access-log", "--no-proxy-headers"]
