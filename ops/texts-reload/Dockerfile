# Release 69 -> 70 reload (docs/OPERATIONS.md). Build from the repository root:
# RAILWAY_DOCKERFILE_PATH=ops/texts-reload/Dockerfile.
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client awscli ca-certificates zstd \
    && rm -rf /var/lib/apt/lists/*
COPY server /srv
RUN pip install --no-cache-dir /srv
ENV PYTHONPATH=/srv
COPY ops/texts-reload/texts.py /usr/local/bin/texts.py
COPY ops/texts-reload/reload.sh /usr/local/bin/reload
ENTRYPOINT ["/bin/bash", "/usr/local/bin/reload"]
