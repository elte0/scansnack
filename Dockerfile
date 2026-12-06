# syntax=docker/dockerfile:1
# Headless image for the `scansnap` command line (AirScan bridge, scanning to a folder).
# The desktop app (PySide6) is not included.
#
# Built from the checked-out repository: update with `git pull`, then build again.
#
#   docker build -t scansnack .
#   docker run -d --name scansnack -p 8090:8090 -v scansnack-config:/config \
#       scansnack --ip <scanner-ip> serve --no-bonjour

FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

FROM python:3.13-slim-bookworm
RUN useradd --create-home --uid 1000 scansnap \
    && mkdir -p /config /scans \
    && chown scansnap:scansnap /config /scans
COPY --from=build /app/.venv /app/.venv
# The host identity (identity.json) lives in $XDG_CONFIG_HOME/scansnap-bridge; keep it in a volume so
# that the scanner recognizes the container again after a restart.
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 XDG_CONFIG_HOME=/config
USER scansnap
WORKDIR /scans
VOLUME ["/config", "/scans"]
EXPOSE 8090
ENTRYPOINT ["scansnap"]
CMD ["--help"]
