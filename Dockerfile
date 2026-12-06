# syntax=docker/dockerfile:1
# Headless image for the `scansnap` command line (AirScan bridge, scanning to a folder).
# The desktop app (PySide6) is not included.
#
# The source is not taken from the build context but fetched from the repository: every build resolves
# REF again and rebuilds when it points to a new commit. REF is a branch, tag or commit.
#
#   docker build -t scansnack .                           # newest commit on main
#   docker build -t scansnack --build-arg REF=v0.6.2 .    # a release
#   docker run -d --name scansnack -p 8090:8090 -v scansnack-config:/config \
#       scansnack --ip <scanner-ip> serve --no-bonjour

FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS build
ARG REPO=https://github.com/elte0/scansnack.git
ARG REF=main
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
ADD ${REPO}#${REF} /app
WORKDIR /app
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
