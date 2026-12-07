# Lumen Console Relay: one small Python process (API, poller, console sockets) and SQLite.
# Base image pinned by digest (python:3.13-slim, read from Docker Hub on 2026-11-28); Dependabot
# keeps it current. Runtime dependencies are hash-pinned wheels (requirements.txt).
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MALLOC_ARENA_MAX=2 \
    RELAY_DATA_DIR=/data

COPY requirements.txt /tmp/requirements.txt
RUN pip install --require-hashes --only-binary=:all: -r /tmp/requirements.txt \
 && rm /tmp/requirements.txt \
 && useradd --system --uid 10001 --home-dir /data --shell /usr/sbin/nologin relay \
 && mkdir -p /data && chown relay:relay /data && chmod 700 /data \
 && printf '#!/bin/sh\nexec python -m lumen_relay "$@"\n' > /usr/local/bin/lumen-relay \
 && chmod 755 /usr/local/bin/lumen-relay

WORKDIR /app
COPY lumen_relay/ /app/lumen_relay/
ENV PYTHONPATH=/app

USER relay
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3).status == 200 else 1)"]

ENTRYPOINT ["python", "-m", "lumen_relay"]
CMD ["serve"]
