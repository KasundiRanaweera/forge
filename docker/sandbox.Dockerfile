# FORGE sandbox image (ADR-008): the toolchains commands may need, a non-root user, nothing else.
#   docker build -f docker/sandbox.Dockerfile -t forge-sandbox:latest .
FROM python:3.12-slim

# Retries: a dropped mirror connection mid-download otherwise fails the whole build.
RUN apt-get update && apt-get install -y --no-install-recommends -o Acquire::Retries=5 \
        git ripgrep curl ca-certificates build-essential procps nodejs npm golang-go \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv pytest ruff mypy

# Non-root user; the container also runs with --read-only, --cap-drop=ALL, no-new-privileges.
RUN useradd --create-home --uid 1000 forge \
    && git config --system --add safe.directory /workspace
USER forge
WORKDIR /workspace
ENV FORGE_IN_CONTAINER=1 PIP_NO_CACHE_DIR=1
CMD ["sleep", "infinity"]
