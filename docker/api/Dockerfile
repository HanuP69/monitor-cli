# The NEXUS API and worker image.
#
# The build context is the repository root so that the package, the schema
# and the knowledge base are all available to the running service.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependencies first, so a code change does not invalidate the layer.
COPY pyproject.toml README.md ./
COPY nexus/ ./nexus/
COPY nexus_core/ ./nexus_core/

# Installs the runtime dependencies and the package itself, which provides
# the `nexus` console script used by the start command below.
RUN pip install --no-cache-dir .

COPY db/ ./db/
COPY knowledge/ ./knowledge/
COPY scripts/ ./scripts/

EXPOSE 8000

HEALTHCHECK --interval=5s --timeout=3s --retries=20 --start-period=10s \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3).status == 200 else 1)"

# The schema is applied on start. The migration takes an advisory lock, so
# this is safe even if `nexus up` migrates from the host at the same time.
CMD ["sh", "-c", "nexus migrate && uvicorn nexus.api.app:app --host 0.0.0.0 --port 8000"]
