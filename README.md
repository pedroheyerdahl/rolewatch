# Rolewatch

Rolewatch is a local inbox for finding jobs abroad, initially configured for applied AI and data engineering from Brazil. It collects complete employer postings, assesses only new versions, and shows the evidence behind each recommendation.

## Start here

Install Docker with Compose v2, then run from this repository:

```sh
docker compose up --build -d
```

Open [Rolewatch](http://localhost:3039) and select **Run search** to scan watched employer boards. The app can collect openings and queue them for manual review without API keys.

The API docs are at [localhost:8039/docs](http://localhost:8039/docs). To stop the app and keep your data, use `docker compose down`. Postgres data lives in the Compose volume. Ports can be changed in a local `.env` using [the example](.env.example).

## Use it for your search

1. Open **Search setup → Search brief**. Set your country of residence, additional work authorizations, employer headquarters preference, minimum and target compensation, role titles, desired work, and work to avoid. Titles guide discovery; desired work guides assessment. Unclear eligibility and undisclosed or incomparable pay remain visible for review.
2. Under **Résumé & skills**, upload a PDF with selectable text, DOCX, or TXT file. Review suggested skills and experience before saving; add or remove skills manually as needed. Confirmed skills and experience support job matching. Replacing a résumé refreshes its imported skills and unedited experience, while preserving manual skills and edited or manual experience.
3. In **Job inbox**, select **Run search**. The discovery agent uses your brief to pick job-board and open-web searches. It sees which results repeat or fail verification, chooses which postings to inspect, and adjusts subsequent searches. It can make up to eight searches and inspect up to 32 leads. Confirmed postings go through the same assessment as watched-board postings. Unchanged jobs reuse their assessments.

### Schedule searches

In **Search runs → Search schedule**, enter daily search times or clear the field to pause. Before the first saved schedule, the worker uses `ROLEWATCH_SEARCH_TIMES` from `.env`. Times are in America/Sao_Paulo. Each slot checks watched employer boards. The first search of the day also checks new Hacker News Jobs posts for supported employer posting links and runs Exa discovery if a key is configured. A collection that starts during the slot satisfies it. When an earlier search is still screening, the next collection runs between batches. Rolewatch starts with the next slot after the worker starts. Keep Docker and the Mac running for scheduled searches.

Search and inspection receipts let a restarted worker continue from completed steps. Openings must be verified against a live employer posting before screening.

To verify specific employer posting links without running a broad search, queue them directly in the worker. Links outside supported job boards require Exa and the configured chat model to verify the employer page. Each link’s outcome and any verification error appear under **Search runs → Run details**.

```sh
docker compose exec -T worker python -m rolewatch.import_links 'https://jobs.lever.co/employer/requisition'
```

Discovery and watched boards share one opening record when they resolve to the same requisition or exact application link. Existing application status takes priority when Rolewatch reconciles duplicates.

## How it works

Next.js provides the job inbox, search setup, and feedback screens. FastAPI exposes the data and review actions. The worker reads employer boards directly, records source health and hashes material evidence before queuing work. Postgres keeps posting identity, application status and graph checkpoints. LangChain structures discovery decisions, posting verification and assessments. LangGraph routes conditional eligibility research and human decisions. Postgres full-text search and pgvector retrieve relevant experience facts.

See the [architecture](docs/ARCHITECTURE.md) and [implementation plan](docs/superpowers/plans/2026-11-19-rolewatch.md).

## Verify and develop

Python 3.12 and [uv](https://docs.astral.sh/uv/) are needed for the server, and Node.js for the web app. Docker builds bundle the runtime.

Tests that need Postgres are skipped unless `ROLEWATCH_TEST_DB_URL` points at an empty, disposable pgvector database. They write fixed rows and expect to start from nothing, so use a new database for each run and never the one you use.

```sh
uv run --locked --python 3.12 --directory server python -m pytest -q
npm --prefix web ci
npm --prefix web run build
```

For an end-to-end benchmark, use a fresh Rolewatch database and run:

```sh
uv run --locked --python 3.12 --directory server python ../scripts/replay.py --restart-worker
```

The replay checks synthetic decisions, review recovery after a worker restart, demo isolation, application status history, and deduplication. Use a fresh Compose project and volume with unique web, API, and database ports. Pass the project and API URL to the script with `--project` and `--api`.

The browser test runs a fixture search, opens a match, and verifies that submitting it moves it to **Applications**. Run it against a fresh test instance on port 3139, or set `ROLEWATCH_BROWSER_URL` to that instance's address.

```sh
cd web
npx playwright install chromium
npx playwright test tests/jobs.spec.mjs
```
