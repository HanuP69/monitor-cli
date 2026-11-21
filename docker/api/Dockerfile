
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY nexus/ ./nexus/
COPY nexus_core/ ./nexus_core/

RUN pip install --no-cache-dir . \
      "langgraph>=1.2" \
      "langgraph-checkpoint-postgres>=3.0,<4"

COPY db/ ./db/
COPY knowledge/ ./knowledge/
COPY scripts/ ./scripts/
COPY nexus.config.json ./nexus.config.json

EXPOSE 8000

HEALTHCHECK --interval=5s --timeout=3s --retries=20 --start-period=10s \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3).status == 200 else 1)"

CMD ["sh", "-c", "nexus migrate && uvicorn nexus.api.app:app --host 0.0.0.0 --port 8000"]
