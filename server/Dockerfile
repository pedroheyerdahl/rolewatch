FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.10.9 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
ARG ROLEWATCH_WORKER_IMAGE=0
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
RUN if [ "$ROLEWATCH_WORKER_IMAGE" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends libatomic1 \
        && uv sync --locked --no-dev --no-install-project --extra worker \
        && playwright install --with-deps --only-shell chromium \
        && rm -rf /var/lib/apt/lists/*; \
    else \
      uv sync --locked --no-dev --no-install-project; \
    fi
COPY rolewatch ./rolewatch
CMD ["uvicorn", "rolewatch.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
