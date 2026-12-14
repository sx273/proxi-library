FROM node:22-bookworm-slim AS node-runtime

FROM python:3.12-slim-bookworm AS production

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends xvfb xauth x11-utils x11vnc novnc libatomic1 ca-certificates ffmpeg mediainfo \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./requirements.txt
ARG MORNYE_VERSION=""
RUN if [ -n "$MORNYE_VERSION" ]; then \
      pip install --no-cache-dir -r requirements.txt "mornye==$MORNYE_VERSION"; \
    else \
      pip install --no-cache-dir -r requirements.txt; \
    fi

RUN apt-get update \
 && python -m playwright install-deps chromium \
 && python -m playwright install chromium \
 && rm -rf /var/lib/apt/lists/*

COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node

COPY app ./app
COPY entrypoint.sh ./entrypoint.sh
RUN chmod +x ./entrypoint.sh

ENV LUCIDADL_HOME=/data/lucidadl \
    MORNYE_DATA_DIR=/data/mornye \
    DASHBOARD_DATA=/data/dashboard \
    MUSIC_ROOT=/music \
    MORNYE_EXT_ALLOW_ANY_WRITE=0 \
    TS_DEBUG_VISIBLE=1

EXPOSE 6067

CMD ["./entrypoint.sh"]

FROM production AS local

FROM production AS default
