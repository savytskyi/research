FROM node:24-bookworm-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8 AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY frontend/ ./
COPY config/cftc_bank_participation.json /app/config/cftc_bank_participation.json
COPY config/cot_calendar.json /app/config/cot_calendar.json
COPY backend/markets/instrument_specs.json /app/backend/markets/instrument_specs.json
COPY LICENSE THIRD_PARTY_NOTICES.md /app/
ARG SR_WEB_BASE=/
ARG VITE_SOURCE_URL
ARG SR_BUILD_REVISION
RUN SR_WEB_BASE="$SR_WEB_BASE" npm run build
RUN npm prune --omit=dev --ignore-scripts --no-audit --no-fund

FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv

FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
ARG SR_WEB_BASE=/
ENV SR_WEB_BASE=$SR_WEB_BASE
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    SR_STORAGE_ROOT=/app SR_SCHEDULER=0 SR_CRYPTO_LIVE=0
WORKDIR /app
# Debian supplies ecCodes with its notices and sources. The eckitlib wheel bundles
# libraries such as OpenSSL 1.1, Kerberos and libunistring without either.
RUN apt-get update && apt-get install -y --no-install-recommends git openssh-client libatomic1 libeccodes0 libstdc++6 \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv sync --locked --no-dev --no-install-project --no-build --no-cache --python /usr/local/bin/python \
        --no-install-package eccodeslib --no-install-package eckitlib
COPY --from=frontend /usr/local/bin/node /usr/local/bin/node
COPY --from=frontend /usr/local/LICENSE /usr/local/share/doc/node/LICENSE
COPY backend/ ./backend/
COPY config/ ./config/
COPY scripts/ ./scripts/
COPY docs/data-sources.md docs/provider-reference.md ./docs/
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY --from=frontend /app/frontend/package.json ./frontend/package.json
COPY --from=frontend /app/frontend/node_modules/ ./frontend/node_modules/
COPY --from=frontend /app/frontend/dist/ ./frontend/dist/
COPY --from=frontend /app/frontend/dist-server/ ./frontend/dist-server/
RUN install -d -o 1000 -g 1000 data state logs reports \
    && install -d -m 1777 /var/lib/sr-plugins
# The configured numeric service UID creates its own mode-0700 directory on first plugin startup.
# A numeric container user may have no passwd entry. DuckDB still needs a writable home directory.
# Web requests can start Python. Keep numerical libraries from using every core per process.
ENV HOME=/tmp OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
ENV SR_WEB_HOST=0.0.0.0
EXPOSE 5310
USER 1000:1000
CMD ["sh", "scripts/compose-start.sh"]
