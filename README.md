# Rolewatch

Rolewatch is a local inbox for finding jobs abroad, initially configured for applied AI and data engineering from Brazil. It collects complete employer postings, assesses only new versions, and shows the evidence behind each recommendation.

## Start here

Install Docker with Compose v2, then run from this repository:

```sh
docker compose up --build -d
```

Open [Rolewatch](http://localhost:3039) and select **Run search** to scan watched employer boards. The app can collect openings and queue them for manual review without API keys.

The API docs are at [localhost:8039/docs](http://localhost:8039/docs). To stop the app and keep your data, use `docker compose down`. Postgres data lives in the Compose volume. Ports can be changed in a local `.env` using [the example](.env.example).

### Host Rolewatch

Expose the Next.js web service over HTTPS and keep FastAPI and Postgres private. Set `API_ORIGIN` on web to the private FastAPI address and `DATABASE_URL` on the API and worker to the same pgvector database. For single-user hosting, set `ROLEWATCH_WEB_PASSWORD` on web and sign in as `rolewatch`. On Railway with WorkOS mode off, the web service returns 503 until you set a password.

For an invite-only pilot, use a separate instance and a dedicated database. Set `ROLEWATCH_AUTH_MODE=workos` on web, API, and worker. Register the web service's HTTPS `/auth/callback` URL in WorkOS and set `ROLEWATCH_AUTH_CALLBACK_URL` to that URL. Set `WORKOS_CLIENT_ID` and `WORKOS_ISSUER` on web and API, `WORKOS_JWKS_URL` on the API, and a random `WORKOS_COOKIE_PASSWORD` of at least 32 characters on web. The WorkOS JWT template must include `email` and `email_verified` for invitation acceptance. See [the environment example](.env.example) for the issuer and JWKS discovery URL.

To invite someone, run `python -m rolewatch.pilot allow person@example.com` in the server environment with `DATABASE_URL` pointing to the pilot database. To move an existing single-user workspace into its owner's WorkOS account, first restore a backup to a separate database. Point `DATABASE_URL` at that copy and run `python -m rolewatch.pilot adopt-owner --expect-database restored_db --subject user_…` before starting the pilot. Use the owner's WorkOS user ID for `--subject`.

## Use it for your search

1. Open **Search setup → Search brief**. Set your country of residence, additional work authorizations, employer headquarters preference, minimum and target compensation, role titles, desired work, and work to avoid. Titles guide discovery; desired work guides assessment. Unclear eligibility and undisclosed or incomparable pay remain visible for review.
2. Under **Résumé & skills**, upload a PDF with selectable text, DOCX, or TXT file. Review suggested skills and experience before saving; add or remove skills manually as needed. Confirmed skills and experience support job matching. Replacing a résumé refreshes its imported skills and unedited experience, while preserving manual skills and edited or manual experience.
3. In **Job inbox**, select **Run search**. Open a role to review the assessment and choose **Mark applied** or **Skip**. Use **Applications**, **Screened out**, and **Skipped** to revisit decisions. **Search runs** shows run details. The discovery agent uses your brief to pick job-board and open-web searches. It sees which results repeat or fail verification, chooses which postings to inspect, and adjusts subsequent searches. It can make up to eight searches and inspect up to 32 leads. Confirmed postings go through the same assessment as watched-board postings. Unchanged jobs reuse their assessments.
4. Restore a screened-out or skipped role to return it to the inbox. You can optionally record a reason when skipping or restoring; **Screening feedback** lists those reasons. Reasons do not automatically change matching.

### Check matching against your decisions

**Ranking history** uses recorded applications and explicit skips, including tracker imports. The inbox ranks eligible roles using learned title preferences and recency. Ranking history compares this ordering with first-seen ordering on previously surfaced roles, holding employers out of training. It also compares historical decisions with saved screening results; imported jobs without an assessment appear in coverage totals.

To compare a changed matcher against your historical decisions, run:

```sh
docker compose exec -T worker python -m rolewatch.baseline --replay-model
```

Replay uses the saved posting and profile. It re-normalizes ATS fields when available for the assessed version and otherwise uses the normalized posting from that assessment. Add `--current-brief` to use the current profile and Search Brief. Replay can incur provider charges.

### Watch employer boards

Rolewatch includes example employer boards. To watch your own, import them from a JSON file:

```sh
python3 scripts/import_sources.py /path/to/sources.json
```

The importer accepts an array or a `{"feeds": [...]}` object with `name`, `kind`, and `url`. It supports public Ashby, Greenhouse, Lever, Workable, Workday, Breezy HR, SmartRecruiters, and Teamtailor boards, including EU Lever. It also supports Strider’s public job board, Codelitt’s Hirelitt board, and the public careers indexes for AgileEngine (`agileengine`) and Howdy (`howdy`). Teamtailor watches read the employer’s paginated JSON feed. Exact-link discovery checks the individual posting. Both paths support tenant subdomains and the verified Flylance custom domain.

Workday and SmartRecruiters watches paginate queries for Brazil and worldwide remote work. Roles already seen on those boards are rechecked by their exact employer link. Breezy watches read the full published board. Exa leads from these platforms are checked against their exact employer requisition.

### Bring over an existing tracker

Export the **Jobs** sheet as an XLSX workbook and keep it outside this repository. With the local app running, preview the import, then repeat the command without `--dry-run` to save it:

```sh
uv run --locked --project server python scripts/import_tracker.py /path/to/tracker.xlsx --dry-run
```

The import keeps application statuses, skips, pay, and posting links. It leaves historical status dates blank when the workbook has no timestamps. Reimporting a tracker updates untouched jobs that still show **Not applied yet** when the tracker records a decision or application for the same posting. Status edits made in Rolewatch take priority. If you have the legacy search configuration, pass `--source-catalog`, `--employer-exclusions`, and `--ledger` with the corresponding local files to migrate focused boards, employer exclusions, and previously seen identities.

### Configure model assessment and discovery

Watched boards can run without provider keys and send undecided candidates to manual review. To enable model assessment and broader discovery, configure the relevant settings in your local `.env`.

```dotenv
OPENAI_API_KEY=your-key
ROLEWATCH_MODEL=openai:gpt-6.1-terra
EXA_API_KEY=your-key
ROLEWATCH_EMBEDDING_MODEL=text-embedding-3-small
ROLEWATCH_SEARCH_TIMES=
```

Choose a chat model that supports structured output. Broader job-board and open-web discovery requires both a chat model and Exa. An unset embedding model uses key-free hashed vectors. Model mode sends relevant posting text and retrieved profile facts to the configured provider and may incur usage charges. After changing `.env`, run `docker compose up --build -d --wait` to apply the settings.

### Schedule searches

In **Search runs → Search schedule**, enter daily search times or clear the field to pause. Before the first saved schedule, the worker uses `ROLEWATCH_SEARCH_TIMES` from `.env`. Times are in America/Sao_Paulo. Each slot checks watched employer boards. The first search of the day also checks new Hacker News Jobs posts for supported employer posting links and runs broader discovery when Exa and a chat model are configured. A collection that starts during the slot satisfies it. When an earlier search is still screening, the next collection runs between batches. Rolewatch starts with the next slot after the worker starts. Keep Docker and the Mac running for scheduled searches.

Broader discovery also searches Jobgether's public API using the saved role titles and work location. Exa resolves those leads to employer postings for verification. Search and inspection receipts let a restarted worker continue from completed steps. Openings must be verified against a live employer posting before screening.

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
