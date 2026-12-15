FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN useradd --create-home --shell /usr/sbin/nologin syncuser \
    && mkdir -p /data \
    && chown syncuser:syncuser /data

WORKDIR /srv/app
COPY app/ ./app/

USER syncuser
VOLUME /data

HEALTHCHECK --interval=5m --timeout=10s --start-period=30s --retries=3 \
    CMD python -m app --healthcheck || exit 1

CMD ["python", "-m", "app"]
