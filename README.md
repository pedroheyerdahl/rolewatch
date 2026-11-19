# Rolewatch

Rolewatch is a local job search inbox for Brazil-based applied AI and data engineering. It collects complete employer postings, assesses only new versions, and shows the evidence behind each recommendation. The dashboard tracks applications and shows board coverage alongside the assessment queue.

## Start here

Install Docker with Compose v2, then run from this repository:

```sh
docker compose up --build -d
```

Open [Rolewatch](http://localhost:3039) and click **Run demo**. The demo uses nine synthetic openings and a synthetic candidate profile. It runs without an account, API key, or model charges.

1. Open **Senior AI Platform Engineer** and inspect the competing fit and location evidence.
2. Choose **Accept match** to resume the paused assessment with your decision.
3. Mark another opening **Submitted** and check **Applications**.
4. Run the demo again. **Coverage** should show the same nine postings and zero new versions.

The API docs are at [localhost:8039/docs](http://localhost:8039/docs). To stop the app and keep your data, use `docker compose down`. Postgres data lives in the Compose volume. Ports can be changed in a local `.env` using [the example](.env.example).

## Use it for your search

1. In **Profile**, add short, verified project facts and languages. The demo keeps using its synthetic profile. Private live assessments use your saved profile.
2. Open **Coverage** and choose **Scan sources**. The starter boards are CaptivateIQ, Sourcegraph, and Fireworks AI. Add employer boards there or import an existing source list using the command below. Public Ashby, Greenhouse, and Lever APIs are supported, including EU Lever.
3. Review plausible matches and uncertainty, and set application statuses as you act on them.

```sh
python3 scripts/import_sources.py /path/to/sources.json
```

The importer accepts an array or a `{"feeds": [...]}` object with `name`, `kind`, and `url`. It skips unsupported providers and reports failed rows. It imports source configuration only.

The default mode fetches live postings on command and sends undecided candidates to manual review. To enable model assessments and semantic profile embeddings, create a local `.env`:

```dotenv
OPENAI_API_KEY=your-key
ROLEWATCH_MODEL=openai:your-chat-model
ROLEWATCH_VERIFY_MODEL=openai:your-verification-model
ROLEWATCH_EMBEDDING_MODEL=text-embedding-3-small
ROLEWATCH_LIVE_INTERVAL_MINUTES=0
```

Choose chat models that support structured output. The verification model is optional and defaults to the primary model in a separate, blind call. An unset embedding model uses key-free hashed vectors. A positive live interval opts into scheduled collection. Restart with `docker compose up -d` after editing `.env`. Model mode sends relevant posting text and retrieved profile facts to the configured provider and may incur usage charges. Keep the instance on localhost for private use.

## How it works

Next.js provides the inbox, tracker, coverage and profile screens. FastAPI exposes the data and review actions. The worker reuses [Jobmaxxing's public employer-board providers](https://github.com/nick-ruzicka/jobmaxxing), records source health and hashes material evidence before queuing work. Postgres keeps posting identity, application status and graph checkpoints. LangChain produces structured assessments. LangGraph routes confirmed conflicts, fit review, blind verification and human decisions. Postgres full-text search and pgvector retrieve relevant experience facts.

See the [architecture](docs/ARCHITECTURE.md) and [implementation plan](docs/superpowers/plans/2026-11-19-rolewatch.md).

## Verify and develop

Python 3.12, [uv](https://docs.astral.sh/uv/) and Node.js are needed for local development. Docker builds bundle the runtime.

```sh
uv run --locked --python 3.12 --directory server python -m pytest -q
npm --prefix web ci
npm --prefix web run build
```

For an end-to-end benchmark, use a fresh Rolewatch database and run:

```sh
uv run --locked --python 3.12 --directory server python ../scripts/replay.py --restart-worker
```

The replay compares decisions with synthetic labels, restarts the worker while a review is paused, and checks that the same review resumes and a submitted application survives unchanged collection. A previously replayed demo database requires an isolated fresh Compose project or volume for the first-run assertions. For a separate project, set unique web, API and database ports and pass the API URL with `--api`.

Fixture replay verifies workflow mechanics. Run records expose chat calls, provider-reported tokens, pending assessments and source failures. With the model configured and the local database running, compare the routed graph with a single assessment on the same synthetic postings:

```sh
uv run --locked --project server --env-file .env python scripts/benchmark_models.py --run-models
```

That command makes billable calls and prints precision, recall, review counts, latency, and chat tokens by approach. Embedding usage is separate. Treat the nine synthetic cases as regression checks and expand the labeled corpus before basing search policy on the results. This release imports source lists and tracks applications locally. Google Sheets and mailbox integration remain in the existing search.
