# syntax=docker/dockerfile:1

# Locked packages published only as an sdist (see the builder stage).
ARG SDIST_ONLY=http-ece

# ---------- Stage 1: builder ----------
# Installs build toolchain + Python deps into an isolated prefix so the
# runtime image never carries a compiler or build headers.
FROM python:3.15-slim AS builder

WORKDIR /build

RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Installs ONLY from the hash-pinned locks (scripts/lock_python_deps.sh), so the
# dependency set changes only when a lock is regenerated and committed:
# --require-hashes rejects any unpinned or tampered file, and --no-deps stops pip
# resolving anything beyond the lock. Every package must be a wheel except
# SDIST_ONLY (published only as an sdist). Those build from their hashed sdist
# against the locked setuptools/wheel (requirements-build.lock, builder stage
# only) with --no-build-isolation, so no unpinned build backend is fetched.
# --ignore-installed: the build lock's packages (e.g. packaging) are already in
# the builder's /usr/local and would otherwise be skipped for /install.
ARG SDIST_ONLY
COPY requirements-build.lock requirements.lock ./
RUN pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: \
        -r requirements-build.lock \
    && pip install --no-cache-dir --require-hashes --no-deps --no-build-isolation \
        --only-binary=:all: --no-binary="$SDIST_ONLY" \
        --ignore-installed --prefix=/install -r requirements.lock


# ---------- Stage 1b: test dependencies ----------
# Test tooling is kept out of the production runtime image.
FROM builder AS test-deps

# The dev lock is a superset of the prod lock with identical shared pins
# (enforced by scripts/check_python_lock.py), so layering /install-dev over
# /install in the test stage changes nothing the runtime stage ships.
ARG SDIST_ONLY
COPY requirements-dev.lock .
RUN pip install --no-cache-dir --require-hashes --no-deps --no-build-isolation \
        --only-binary=:all: --no-binary="$SDIST_ONLY" \
        --ignore-installed --prefix=/install-dev -r requirements-dev.lock


# ---------- Stage 2: runtime ----------
# Slim image, no compiler, no build headers -- only what's needed to run.
FROM python:3.15-slim AS runtime

# libpq5 (not libpq-dev) is the runtime-only Postgres client library
# asyncpg/psycopg-style connections need; curl is intentionally NOT
# installed here -- health checks use Python's stdlib instead (see
# docker-compose.yml), keeping the runtime image minimal.
# docker-cli is installed for sandbox worker to spawn containers; git is
# used by the AI Coding Environment (clone/worktree/commit/push, run as a
# hardened subprocess -- see app/code/git.py).
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends libpq5 docker.io docker-cli fonts-dejavu-core git ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 --shell /usr/sbin/nologin appuser

# Copy seccomp profile for sandbox containers
COPY --chown=appuser:appuser app/sandbox/seccomp-profile.json /etc/docker/seccomp-profile.json

COPY --from=builder /install /usr/local

# Uploaded-file storage. Created here, owned by the app user, so a named
# volume mounted over it inherits that ownership on first use (the
# container root filesystem is read-only; only this path is writable).
RUN mkdir -p /var/lib/ai-agent/files && chown appuser:appuser /var/lib/ai-agent/files \
    && chmod 700 /var/lib/ai-agent/files \
    && mkdir -p /var/lib/ai-agent/code && chown appuser:appuser /var/lib/ai-agent/code \
    && chmod 700 /var/lib/ai-agent/code

WORKDIR /app

COPY --chown=appuser:appuser app ./app
COPY --chown=appuser:appuser alembic.ini ./alembic.ini
COPY --chown=appuser:appuser pytest.ini ./pytest.ini

# Build identity (CI passes these; see .github/workflows/release.yml).
ARG RELEASE_VERSION=""
ARG RELEASE_COMMIT=""

# OCI image labels: which commit an image was built from is readable with
# `docker image inspect` without starting it (empty for ad-hoc dev builds).
LABEL org.opencontainers.image.title="ai-agent-platform" \
      org.opencontainers.image.revision="${RELEASE_COMMIT}" \
      org.opencontainers.image.version="${RELEASE_VERSION}"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    BUILD_VERSION=${RELEASE_VERSION} \
    BUILD_COMMIT=${RELEASE_COMMIT}

USER appuser

# No default CMD -- docker-compose.yml sets the exact command per
# service (uvicorn for the API, celery for the worker, alembic for the
# one-off migrate job), since all three run from this same image.

# ---------- Stage 3: test ----------
# Development/test image only. Production services never use this stage.
FROM runtime AS test

# apparmor-parser for profile syntax validation tests (must run as root)
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends apparmor-utils \
    && rm -rf /var/lib/apt/lists/*

COPY --from=test-deps /install-dev /usr/local
COPY --chown=appuser:appuser tests ./tests

USER appuser

CMD ["python", "-m", "pytest", "tests/", "-v"]
