ARG ROLEWATCH_WORKER_IMAGE=0
FROM python:3.12-slim-bookworm AS server
COPY --from=ghcr.io/astral-sh/uv:0.10.9 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

FROM server AS runtime-0
RUN uv sync --locked --no-dev --no-install-project

FROM server AS runtime-1
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && uv sync --locked --no-dev --no-install-project --extra worker \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 rolewatch
ENV HOME=/home/rolewatch
USER rolewatch

FROM runtime-${ROLEWATCH_WORKER_IMAGE}
COPY rolewatch ./rolewatch
CMD ["uvicorn", "rolewatch.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
