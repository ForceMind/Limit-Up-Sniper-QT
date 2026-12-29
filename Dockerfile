ARG USE_CN_MIRROR=0
ARG NPM_REGISTRY=https://registry.npmmirror.com
ARG PYPI_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple
ARG PYPI_FALLBACK=https://mirrors.aliyun.com/pypi/simple
ARG BACKEND_EXTRAS=

FROM node:20-alpine AS frontend-builder
ARG USE_CN_MIRROR=0
ARG NPM_REGISTRY=https://registry.npmmirror.com
WORKDIR /build
RUN if [ "$USE_CN_MIRROR" = "1" ]; then npm config set registry "$NPM_REGISTRY"; fi && \
    npm install -g pnpm@9
RUN if [ "$USE_CN_MIRROR" = "1" ]; then pnpm config set registry "$NPM_REGISTRY"; fi
COPY frontend/package.json frontend/pnpm-lock.yaml* ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

FROM node:20-alpine AS desktop-builder
ARG USE_CN_MIRROR=0
ARG NPM_REGISTRY=https://registry.npmmirror.com
WORKDIR /build
RUN if [ "$USE_CN_MIRROR" = "1" ]; then npm config set registry "$NPM_REGISTRY"; fi && \
    npm install -g pnpm@9.10.0
RUN if [ "$USE_CN_MIRROR" = "1" ]; then pnpm config set registry "$NPM_REGISTRY"; fi
COPY backend/user_frontend_desktop/package.json backend/user_frontend_desktop/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY backend/user_frontend_desktop/ ./
RUN pnpm build

FROM python:3.11-slim AS runtime
ARG USE_CN_MIRROR=0
ARG PYPI_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple
ARG PYPI_FALLBACK=https://mirrors.aliyun.com/pypi/simple
ARG BACKEND_EXTRAS=
WORKDIR /app

RUN if [ "$USE_CN_MIRROR" = "1" ]; then \
      pip install --no-cache-dir uv -i "$PYPI_INDEX" || \
      pip install --no-cache-dir uv -i "$PYPI_FALLBACK" || \
      pip install --no-cache-dir uv; \
    else \
      pip install --no-cache-dir uv; \
    fi

COPY README.md /README.md
COPY backend/pyproject.toml backend/uv.lock* ./
RUN if [ "$USE_CN_MIRROR" = "1" ]; then \
      export UV_DEFAULT_INDEX="$PYPI_INDEX" UV_EXTRA_INDEX_URL="$PYPI_FALLBACK"; \
    fi; \
    set -- --no-dev; \
    for extra in $BACKEND_EXTRAS; do \
      set -- "$@" --extra "$extra"; \
    done; \
    uv sync --frozen "$@"

COPY backend/app ./app
COPY tiers.yaml /app/tiers.yaml
ENV STATIC_DIR=/app/static \
    TIERS_YAML=/app/tiers.yaml \
    DATA_DIR=/app/data

COPY --from=frontend-builder /build/dist ./static
COPY backend/user_frontend ./user_frontend
COPY --from=desktop-builder /build/dist ./user_frontend_desktop/dist


ENV PYTHONPATH=/app \
    MALLOC_ARENA_MAX=2
EXPOSE 3018

CMD ["/app/.venv/bin/python", "-m", "uvicorn", "app.qt_start:app", "--host", "0.0.0.0", "--port", "3018"]
