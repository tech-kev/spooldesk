# syntax=docker/dockerfile:1

# ---- 1) CSS mit der Tailwind-Standalone-CLI bauen (kein Node nötig) -------------------
FROM debian:trixie-slim AS css
ARG TAILWIND_VERSION=v4.3.5
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN case "${TARGETARCH:-amd64}" in arm64) arch=arm64 ;; *) arch=x64 ;; esac \
    && curl -fsSL -o /usr/local/bin/tailwindcss \
       "https://github.com/tailwindlabs/tailwindcss/releases/download/${TAILWIND_VERSION}/tailwindcss-linux-${arch}" \
    && chmod +x /usr/local/bin/tailwindcss
WORKDIR /src
COPY app/templates app/templates
COPY app/static app/static
RUN tailwindcss -i app/static/css/input.css -o app/static/css/app.css --minify

# ---- 2) Python-Abhängigkeiten ------------------------------------------------------------
FROM python:3.13-slim AS deps
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY requirements.txt /tmp/requirements.txt
RUN pip install --prefix=/install -r /tmp/requirements.txt

# ---- 3) Laufzeit-Image ---------------------------------------------------------------------
FROM python:3.13-slim
LABEL org.opencontainers.image.source="https://github.com/tech-kev/spooldesk" \
      org.opencontainers.image.description="SpoolDesk – Spulenverwaltung für Spoolman mit Filamentwaage" \
      org.opencontainers.image.licenses="MIT"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/data LOG_DIR=/app/logs PUID=1000 PGID=1000 TZ=Europe/Berlin
COPY --from=deps /install /usr/local
WORKDIR /app
COPY app ./app
COPY --from=css /src/app/static/css/app.css ./app/static/css/app.css
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh && mkdir -p /app/data /app/logs
EXPOSE 5000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:5000/healthz', timeout=4).status == 200 else 1)"
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "5000", "--no-server-header", "--timeout-graceful-shutdown", "3"]
