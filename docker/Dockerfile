# Stage 1: Build Vue 3 frontend
FROM node:22-alpine AS frontend-builder
WORKDIR /build/frontend
COPY frontend/package*.json ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi
COPY frontend/ ./
RUN npm run build

# Stage 2: Runtime image (Python 3.12 + FFmpeg + fpcalc + gosu)
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MIUFY_MUSIC_DIR=/music \
    MIUFY_DATA_DIR=/data \
    MIUFY_PORT=8004 \
    MIUFY_FRONTEND_DIST=/app/frontend/dist \
    TZ=Asia/Shanghai

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        libchromaprint-tools \
        gosu \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/backend
COPY backend/pyproject.toml ./
COPY backend/alembic.ini ./
COPY backend/alembic ./alembic
COPY backend/app ./app
RUN pip install --no-cache-dir .

COPY --from=frontend-builder /build/frontend/dist /app/frontend/dist
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && mkdir -p /music /data

EXPOSE 8004

HEALTHCHECK --interval=30s --timeout=5s --retries=3 --start-period=15s \
  CMD python3 -c "import os, urllib.request; p = os.environ.get('MIUFY_PORT', '8004'); urllib.request.urlopen(f'http://127.0.0.1:{p}/api/health')"

ENTRYPOINT ["/entrypoint.sh"]
