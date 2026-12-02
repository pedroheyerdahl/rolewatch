# Rolewatch

Rolewatch is a job-search inbox for finding work abroad. It verifies employer postings, shows the evidence behind each assessment, and tracks application decisions.

## Run locally

```sh
docker compose up --build -d --wait
```

Open [Rolewatch](http://localhost:3039). Docker Compose v2 runs the web app, API, worker, and Postgres on your machine. Without model credentials, Rolewatch can refresh watched boards and queue jobs for manual review. `docker compose down` stops the app and keeps the database volume. Use [.env.example](.env.example) to find the port and provider settings.

For hosted WorkOS setup, pilot invites, and owner migration, see [the operations guide](docs/OPERATIONS.md).

## Search and review jobs

1. Start with **Get started** in the Job inbox or open **Settings → Profile**. With a search model configured, import a PDF with selectable text, DOCX, or TXT file to fill work history, skills, education, certifications, and languages. Edit the populated fields and add anything missing, including specific skills you do not have.
2. Open **Search preferences** and ask AI to suggest role titles and responsibilities from your profile. Add an optional prompt to steer the results, then review and save your search targets. Save your country of residence, minimum pay, and target responsibilities before your first search. Use the company controls on the same page to watch or block employers.
3. Run a search from the **Job inbox**. Review each role's evidence, then **Mark applied** or **Skip**. Revisit decisions under **Applications**, **Screened out**, and **Skipped**. Open **Screening feedback** from **Screened out** or **Skipped** to see recorded reasons.

Use **Settings → Schedule** to pick daily times, weekly days, an hourly interval with a first search date and time, a one-time search, or a five-field cron expression. Choose the time zone for your schedule. Select **Paused** to stop automatic searches. Open **Search runs** from the inbox status or Schedule to see results and source issues. `ROLEWATCH_SEARCH_TIMES` supplies daily times until you save a schedule. The first full search of the day checks public discovery sources, and later scheduled refreshes scan watched boards.

### Enable model assessment and discovery

With the default Compose setup, set `OPENAI_API_KEY` and set `ROLEWATCH_MODEL` to an `openai:` chat model that supports structured output. Set `EXA_API_KEY` to let the discovery agent search boards and the web and look up employer postings for Jobgether leads. Apply changes with `docker compose up -d --wait`.

Custom web postings need both quoted evidence and a trusted employer host. Scale AI and dbt Labs have built-in entries. To verify other custom sites, set `ROLEWATCH_EMPLOYER_DOMAINS` on the worker to a JSON object mapping independently verified hostnames to employer names, for example `{"careers.example.com":"Example Company"}`. Supported job boards use their own verification paths. Unknown custom hosts remain unverified.

When you click **Autofill profile**, Rolewatch sends the résumé’s extracted text, including any contact details, to the configured AI service to draft your profile. You can compare rewritten experience with original excerpts and edit the draft before saving it for job matching. AI screening sends the posting and your saved profile to the service. Search target suggestions send any instructions you enter and relevant profile details. Provider calls can incur charges.

## Bring your own sources and history

Import watched boards from an array or a `{"feeds": [...]}` object with `name`, `kind`, and `url` for each board. Supported sources include Ashby, Greenhouse, Lever, Workable, Workday, Breezy HR, SmartRecruiters, Teamtailor, Strider, Codelitt, AgileEngine, and Howdy.

```sh
python3 scripts/import_sources.py /path/to/sources.json
```

To check individual employer postings, pass their URLs to the worker. Open-web links need Exa and a chat model for verification. **Search runs → Run details** shows each link's outcome.

```sh
docker compose exec -T worker python -m rolewatch.import_links 'https://jobs.lever.co/employer/requisition'
```

To import application history, export the **Jobs** sheet as an XLSX workbook outside the repository. Preview the import, then repeat without `--dry-run` to save. Reimports preserve decisions you edited in Rolewatch. Run the command with `--help` for the optional source catalog, employer exclusions, and prior posting ledger.

```sh
uv run --locked --project server python scripts/import_tracker.py /path/to/tracker.xlsx --dry-run
```

## Check search quality

Open `/?view=baseline` to compare recommendations with first-seen ordering on previously surfaced roles, using applications and explicit skips as labels. The page also shows how saved screening decisions compare with those labels. To replay a changed matcher against saved assessments, run the following command. Add `--current-brief` to use your current profile and brief. Model replay can incur provider charges.

```sh
docker compose exec -T worker python -m rolewatch.baseline --replay-model
```

## Develop and verify

Use Python 3.12 with [uv](https://docs.astral.sh/uv/) and Node.js 22. The unit lane needs no database. To run the database lane, set `ROLEWATCH_TEST_DB_URL` to a PostgreSQL database whose role can create and drop disposable test databases. The local [API docs](http://localhost:8039/docs) are available when Compose is running.

```sh
uv run --locked --python 3.12 --directory server python -m pytest tests/unit
uv run --locked --python 3.12 --directory server python -m pytest tests/db
npm --prefix web ci
npm --prefix web run build
```

Run Playwright against a disposable Compose instance. Set `ROLEWATCH_BROWSER_URL` to its web address (Compose defaults to port 3039). The pilot specs run when `ROLEWATCH_TEST_PILOT_URL` and `ROLEWATCH_TEST_UNCONFIGURED_URL` point to the WorkOS and unconfigured Railway fixtures used in CI.

```sh
cd web
npx playwright install chromium
ROLEWATCH_BROWSER_URL=http://localhost:3039 npx playwright test
```

To exercise screening and review recovery across a worker restart, run the synthetic replay from the repo root. Pass the disposable Compose project with `--project` and its API address with `--api`.

```sh
uv run --locked --python 3.12 --directory server python ../scripts/replay.py --restart-worker --project rolewatch-test --api http://127.0.0.1:8139
```

For production logs and worker health checks, see [Observability](docs/OBSERVABILITY.md).
