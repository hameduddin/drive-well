FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DRIVEWELL_HOST=0.0.0.0 \
    DRIVEWELL_PORT=8080 \
    DRIVEWELL_PUBLIC=1 \
    DRIVEWELL_CACHE_DIR=/tmp/drivewell-cache

WORKDIR /app

RUN groupadd --system drivewell \
    && useradd --system --gid drivewell --create-home --home-dir /home/drivewell drivewell \
    && mkdir -p /tmp/drivewell-cache \
    && chown -R drivewell:drivewell /app /tmp/drivewell-cache

COPY --chown=drivewell:drivewell drivewell /app/drivewell

USER drivewell

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python3 -c "import os, urllib.request; port = os.environ.get('DRIVEWELL_PORT') or os.environ.get('PORT') or '8080'; urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=3)" || exit 1

CMD ["python3", "-m", "drivewell", "serve", "--no-open"]
