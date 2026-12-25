# syntax=docker/dockerfile:1
# Multi-stage slim Dockerfile (~300 MB with CITEFLOW_EXTRAS=office, zero PyTorch).
# Build full local neural image via: docker build --build-arg CITEFLOW_EXTRAS=all -t citeflow:neural .

FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

ARG CITEFLOW_EXTRAS=office

WORKDIR /build
COPY pyproject.toml README.md ./
COPY citeflow ./citeflow

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir ".[${CITEFLOW_EXTRAS}]"

FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}" \
    CITEFLOW_HOST=0.0.0.0 \
    CITEFLOW_PORT=8790 \
    CITEFLOW_AUTH_MODE=required \
    CITEFLOW_USE_PERSISTENT_STORE=1

WORKDIR /app

RUN groupadd --system citeflow && useradd --system --gid citeflow --home /app citeflow

COPY --from=builder /opt/venv /opt/venv
COPY data ./data

RUN mkdir -p /app/.runtime /app/results \
    && chown -R citeflow:citeflow /app

USER citeflow

EXPOSE 8790

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/healthz', timeout=3)"

CMD ["citeflow", "serve"]
