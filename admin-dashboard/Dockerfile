FROM python:3.15-alpine

ARG DASHBOARD_VERSION=dev
LABEL org.opencontainers.image.title="MinusPod admin dashboard" \
      org.opencontainers.image.description="Standalone admin dashboard for AdSieve and Culvert servers" \
      org.opencontainers.image.source="https://github.com/ttlequals0/MinusPod" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${DASHBOARD_VERSION}"

# The server is stdlib only: patch the base packages and drop the packaging tools.
RUN apk upgrade --no-cache \
    && python -m pip uninstall -y setuptools wheel pip \
    && rm -rf /usr/local/lib/python3*/ensurepip/_bundled /usr/local/lib/python3*/site-packages/setuptools*

RUN addgroup -S -g 10001 dashboard && adduser -S -u 10001 -G dashboard -h /app dashboard \
    && mkdir -p /data && chown dashboard:dashboard /data

WORKDIR /app
COPY server.py VERSION ./
COPY static ./static

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DASHBOARD_DATA_DIR=/data

USER dashboard
VOLUME /data
EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('DASHBOARD_PORT','8090'),timeout=3)"]

CMD ["python", "server.py"]
