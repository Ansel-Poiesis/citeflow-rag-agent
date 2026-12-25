# syntax=docker/dockerfile:1
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    CITEFLOW_HOST=0.0.0.0 \
    CITEFLOW_PORT=8790 \
    CITEFLOW_AUTH_MODE=required \
    CITEFLOW_USE_PERSISTENT_STORE=1

WORKDIR /app

# Create unprivileged runtime user
RUN groupadd --system citeflow && useradd --system --gid citeflow --home /app citeflow

COPY pyproject.toml README.md ./
COPY citeflow ./citeflow
COPY data ./data

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir . \
    && mkdir -p /app/.runtime /app/results \
    && chown -R citeflow:citeflow /app

USER citeflow

EXPOSE 8790

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/healthz', timeout=3)"

CMD ["python", "-m", "citeflow.server"]
