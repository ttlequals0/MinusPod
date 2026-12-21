FROM python:3.15-alpine

RUN addgroup -S -g 10001 dashboard && adduser -S -u 10001 -G dashboard -h /app dashboard \
    && mkdir -p /data && chown dashboard:dashboard /data

WORKDIR /app
COPY server.py ./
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
