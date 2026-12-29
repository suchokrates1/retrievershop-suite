# syntax=docker/dockerfile:1

FROM python:3.12-slim AS builder

ENV VIRTUAL_ENV=/opt/venv
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

WORKDIR /app

RUN python -m venv "$VIRTUAL_ENV"

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libsqlite3-dev \
    cups-client \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY magazyn/ /app/magazyn/
COPY alembic.ini /app/alembic.ini
COPY migrations/ /app/migrations/
COPY scripts/ops/refresh_allegro_token.py /app/scripts/ops/refresh_allegro_token.py
COPY scripts/ops/repair_order_size_mismatches.py /app/scripts/ops/repair_order_size_mismatches.py


FROM python:3.12-slim AS runtime

ENV VIRTUAL_ENV=/opt/venv
ENV PATH="$VIRTUAL_ENV/bin:$PATH"
ENV TZ=Europe/Warsaw

WORKDIR /app

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    cups-client \
    curl \
    fonts-dejavu-core \
    libharfbuzz-subset0 \
    libpango-1.0-0 \
    libpangoft2-1.0-0 \
    tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo $TZ > /etc/timezone \
    && mkdir -p /etc/cups \
    && echo "ServerName /var/run/cups/cups.sock" > /etc/cups/client.conf

RUN groupadd --system magazyn && \
    useradd --system --gid magazyn --home /app magazyn

COPY --from=builder --chown=magazyn:magazyn $VIRTUAL_ENV $VIRTUAL_ENV
COPY --from=builder --chown=magazyn:magazyn /app /app

COPY --chown=magazyn:magazyn magazyn/entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

USER magazyn

EXPOSE 8000

ENTRYPOINT ["/app/entrypoint.sh"]
