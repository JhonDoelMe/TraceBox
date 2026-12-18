# -----------------------------------------------------------------------------
# Stage 1: Build stage (isolated virtualenv for dependencies)
# -----------------------------------------------------------------------------
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY backend/requirements.txt /build/requirements.txt
RUN pip install --no-cache-dir -r /build/requirements.txt

# -----------------------------------------------------------------------------
# Stage 2: Runtime stage (lean, non-root)
# -----------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# Create non-root user (UID/GID 10001) and install DejaVu fonts for Cyrillic PDF reports
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --create-home appuser

COPY --from=builder /opt/venv /opt/venv

# Copy application code, frontend assets, SDK plugins, templates & packager
COPY backend /app/backend
COPY frontend /app/frontend
COPY sdk /app/sdk
COPY deploy /app/deploy
COPY scripts/build_install_zip.py /app/scripts/build_install_zip.py
COPY LICENSE README.md .env.example Dockerfile .dockerignore docker-compose.yml /app/

# Build standalone Zero-.env install.zip + .sha256 for public /downloads & prepare data dir
RUN python /app/scripts/build_install_zip.py \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app

USER appuser
WORKDIR /app/backend

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health/ready', timeout=3)" || exit 1

CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8090 --proxy-headers --forwarded-allow-ips=\"${FORWARDED_ALLOW_IPS:-127.0.0.1,172.17.0.1}\""]
