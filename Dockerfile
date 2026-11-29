# multi stage to build tube archivist
# build python wheel, download and extract ffmpeg, copy into final image
# syntax=docker/dockerfile:1

# SPA stages are conditional: default 1 keeps building the React bundle until
# cutover. At cutover pass --build-arg BUILD_SPA=0 (or flip the default): the
# npm/vite work becomes a no-op while the stages and every COPY --from target
# still exist, so the one-line change is the only cutover edit needed.
ARG BUILD_SPA=1

FROM node:24.22.1-alpine AS npm-builder
ARG BUILD_SPA
COPY frontend/package.json frontend/package-lock.json /
RUN --mount=type=cache,target=/root/.npm \
    if [ "$BUILD_SPA" = "1" ]; then \
        npm ci --no-audit --no-fund; \
    else \
        mkdir -p /node_modules /frontend/dist && touch /frontend/dist/.spa-skip; \
    fi

FROM node:24.22.1-alpine AS node-builder
ARG BUILD_SPA
COPY --from=npm-builder ./node_modules /frontend/node_modules
COPY ./frontend /frontend
WORKDIR /frontend
RUN if [ "$BUILD_SPA" = "1" ]; then npm run build:deploy; \
    else mkdir -p dist && touch dist/.spa-skip; fi
WORKDIR /

# Update pip's bundled trust store for all Python stages
FROM python:3.14.9-slim-trixie AS python-base

RUN pip install --no-cache-dir --upgrade 'pip>=26.2.2'

# First stage to build python wheel
FROM python-base AS builder

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        gcc \
        git \
        libldap2-dev \
        libsasl2-dev \
        libssl-dev \
    && rm -rf /var/lib/apt/lists/*

# install requirements
COPY ./backend/requirements.txt /requirements.txt
ENV VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

RUN --mount=type=cache,target=/root/.cache/pip \
    python -m venv "$VIRTUAL_ENV" \
    && pip install --no-cache-dir --upgrade 'pip>=26.2.2' \
    && pip install -r /requirements.txt

# build ffmpeg
FROM python-base AS ffmpeg-builder

ARG TARGETPLATFORM

COPY docker_assets/ffmpeg_download.py ffmpeg_download.py
RUN python ffmpeg_download.py $TARGETPLATFORM

# build final image
FROM python-base AS tubearchivist

ENV PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    HOME=/tmp

COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

# copy build requirements
COPY --from=builder /opt/venv /opt/venv

# copy ffmpeg
COPY --from=ffmpeg-builder \
    ./ffmpeg/ffmpeg \
    ./ffprobe/ffprobe \
    /usr/bin/

# install distro packages needed
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        atomicparsley \
        tini \
        curl \
    && mkdir -p /cache /youtube \
    && rm -rf /var/lib/apt/lists/*

# copy application into container
COPY ./backend /app
COPY --chmod=755 \
    ./docker_assets/run.sh \
    ./docker_assets/backend_start.py \
    ./docker_assets/beat_auto_spawn.sh \
    /app/

COPY --from=node-builder ./frontend/dist /app/static

RUN python /app/manage.py collectstatic --noinput -c

# volumes
VOLUME ["/cache", "/youtube"]

# start
WORKDIR /app
EXPOSE 8000

ENTRYPOINT ["/bin/tini", "--"]
CMD ["./run.sh"]
