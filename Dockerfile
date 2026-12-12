FROM node:22-alpine AS frontend
WORKDIR /ui
COPY dashboard/ ./
ARG VITE_SHOW_GITHUB=false
RUN npm ci --no-audit --no-fund && npm run build
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MIGRATIONS_DIR=/app/migrations
COPY pyproject.toml constraints-tested.txt ./
COPY signalflex ./signalflex
COPY migrations ./migrations
COPY scripts ./scripts
COPY --from=frontend /ui/dist ./dashboard_dist
RUN pip install --no-cache-dir -c constraints-tested.txt . && useradd --create-home appuser
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=6s --start-period=30s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=5)"
CMD ["sh", "-c", "python -m signalflex.migrate && exec uvicorn signalflex.api:app --host 0.0.0.0 --port 8000"]
