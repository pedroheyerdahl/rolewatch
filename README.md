# Rolewatch

Rolewatch is a job-search inbox for finding work abroad. It verifies employer postings, shows the evidence behind each assessment, and tracks application decisions. The default search brief targets applied AI and data engineering roles from Brazil.

## Run locally

```sh
docker compose up --build -d --wait
```

Open [Rolewatch](http://localhost:3039). Docker Compose v2 runs the web app, API, worker, and Postgres on your machine. The default setup collects live postings without provider keys and queues unresolved assessments for manual review. `docker compose down` stops the app and keeps the database volume. Use [.env.example](.env.example) to find the port and provider settings.

For hosted WorkOS setup, pilot invites, and owner migration, see [the architecture](docs/ARCHITECTURE.md#hosted-deployment).

## Search and review jobs

1. Open **Setup → Search brief** to set where you can work, your pay range and employer preference, and the work you want to do or avoid. Role titles guide discovery. The work itself drives assessment.
2. In **Résumé & skills**, add skills and experience manually or import a PDF with selectable text, DOCX, or TXT file. Review the suggested skills and experience before saving. Replacing a résumé preserves manual skills and experience and any imported experience you edited.
3. Select **Run search** in the **Job inbox**. Review each role's evidence, then **Mark applied** or **Skip**. Revisit decisions under **Applications**, **Screened out**, and **Skipped**. If you record a reason when skipping or restoring a role, it appears in **Screening feedback**.

Use **Setup → Schedule** to set daily times in `America/Sao_Paulo`. **Search runs** also links to the schedule and shows search progress, results, and source issues. Clear the saved schedule to pause. `ROLEWATCH_SEARCH_TIMES` supplies comma-separated times until you save your first schedule. The first full search of the day checks public discovery sources, and later scheduled refreshes scan watched boards.

### Enable model assessment and discovery

With the default Compose setup, set `OPENAI_API_KEY` and set `ROLEWATCH_MODEL` to an `openai:` chat model that supports structured output. Set `EXA_API_KEY` to enable Jobgether lead lookup and, with a chat model, adaptive board and web discovery. Set `ROLEWATCH_EMBEDDING_MODEL` for OpenAI embeddings or leave it empty to use local hashed vectors. Apply changes with `docker compose up -d --wait`.

Model mode sends relevant posting text and approved profile facts to the model provider. A configured embedding provider also receives text for retrieval. Provider calls can incur charges.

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

**Ranking history** compares recommendations with first-seen ordering on previously surfaced roles, using applications and explicit skips as labels. It also shows how saved screening decisions compare with those labels. To replay a changed matcher against saved assessments, run the following command. Add `--current-brief` to use your current profile and brief. Model replay can incur provider charges.

```sh
docker compose exec -T worker python -m rolewatch.baseline --replay-model
```

## Develop and verify

Use Python 3.12 with [uv](https://docs.astral.sh/uv/) and Node.js 22. Set `ROLEWATCH_TEST_DB_URL` to a fresh, disposable pgvector database to include database tests. The local [API docs](http://localhost:8039/docs) are available when Compose is running.

```sh
uv run --locked --python 3.12 --directory server python -m pytest -q
npm --prefix web ci
npm --prefix web run build
```

The jobs browser tests exercise the API and worker with synthetic postings. Run them against a disposable Compose instance and set `ROLEWATCH_BROWSER_URL` if its web port differs from 3139.

```sh
cd web
npx playwright install chromium
npx playwright test tests/jobs.spec.mjs
```

To exercise screening and review recovery across a worker restart, run the synthetic replay from the repo root. Pass the disposable Compose project with `--project` and its API address with `--api`.

```sh
uv run --locked --python 3.12 --directory server python ../scripts/replay.py --restart-worker --project rolewatch-test --api http://127.0.0.1:8139
```
