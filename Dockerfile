# Stage 1: Build responsive Web SPA
FROM node:20-slim AS web-builder
WORKDIR /build/apps/web
COPY apps/web/package.json ./
RUN npm install --no-audit --no-fund
COPY apps/web/ ./
RUN npm run build

# Stage 2: Cloud Python FastAPI service hosting API + SPA
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DING_HOME=/data \
    DING_HOST=0.0.0.0 \
    DING_PORT=8080

WORKDIR /app
COPY services/chassis/requirements.txt ./services/chassis/requirements.txt
RUN pip install --no-cache-dir -r services/chassis/requirements.txt

COPY services/chassis ./services/chassis
COPY assets/dingyuanying ./assets/dingyuanying
COPY --from=web-builder /build/apps/web/dist ./apps/web/dist

RUN mkdir -p /data
VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=3)"

WORKDIR /app/services/chassis
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
