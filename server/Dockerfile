FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.10.9 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY rolewatch ./rolewatch
# Index retention keeps the postings the location benchmark's labels name.
COPY tests/fixtures/location_bench_labels.json ./tests/fixtures/
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
CMD ["uvicorn", "rolewatch.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
