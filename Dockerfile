FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .
COPY CHANGELOG.md .
COPY zankode ./zankode

# Non-root runtime user. /data holds the SQLite database and must be writable,
# so the deployment mounts a volume there and keeps it owned by this uid (10001).
RUN useradd -m -u 10001 zankode \
    && mkdir -p /data \
    && chown -R zankode:zankode /data /app
USER zankode

VOLUME ["/data"]

HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
    CMD ["python", "-m", "zankode.health"]

CMD ["python", "main.py"]
