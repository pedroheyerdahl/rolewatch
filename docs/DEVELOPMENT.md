# Rolewatch development guide

## Run locally

Copy `.env.example` to `.env` and set `OPENAI_API_KEY`.
For Jev screening, also set `ROLEWATCH_AI_ENGINE=jev` and `AI_GATEWAY_API_KEY`. Add
`EXA_API_KEY` for broader web discovery. Then start the app.

```sh
docker compose up --build -d --wait
```

Open the [Rolewatch workspace](http://localhost:3039/inbox) or [public landing page](http://localhost:3039). Docker Compose v2 runs `python -m rolewatch.pilot migrate` before starting the API and worker. The migration prepares the local workspace, which opens without sign-in. `docker compose down` stops the app and keeps the database volume.

For hosted WorkOS setup and pilot invites, see [the operations guide](OPERATIONS.md).

## Search and review jobs

Rolewatch searches for jobs you can do from your country of residence. Select remote, hybrid, on-site, or any combination in Search preferences. Leave the choices empty to search across arrangements. Select any target levels to guide discovery and break ties in Recommended. Openings at other or unclear levels can still appear. Pay preferences are optional. Rolewatch compares published base pay in your selected currency with your minimum and uses your target to rank matches. Verified openings with unclear eligibility or incomparable pay can still appear in the inbox.

1. Start with **Find your first roles** in the Job inbox or open **Settings → Profile**. With `OPENAI_API_KEY` set, import a PDF with selectable text, DOCX, or TXT file to fill work history, skills, education, certifications, and languages. Edit the populated fields and add anything missing, including specific skills you do not have.
2. Open **Search preferences** and ask AI to suggest role titles and responsibilities from your profile. Add an optional prompt to steer the results, then review and save your search targets. Save your country of residence and target responsibilities before your first search. Add preferred employers if you want some queries focused on them. Use the company controls on the same page to watch boards or block employers.
3. Run a search from the **Job inbox**. Review each role's evidence, then **Mark applied** or **Skip**. Revisit decisions under **Applications**, **Screened out**, and **Skipped**. Open **Screening feedback** from **Screened out** or **Skipped** to see recorded reasons.

Use **Settings → Schedule** to pick daily times or weekly days in your time zone. Select **Paused** to stop automatic searches. Open **Search runs** from the sidebar to see results and source issues. The first full search of the day checks broad public discovery sources. Later scheduled refreshes check watched boards and can also search for openings at preferred employers when OpenAI and Exa are configured.

### Model assessment and discovery

Rolewatch uses `OPENAI_API_KEY` for résumé import, search suggestions, discovery, and screening. Set `EXA_API_KEY` to let the discovery agent search boards and the web and look up employer postings for Jobgether leads. See [Switch screening engines](OPERATIONS.md#switch-screening-engines) to use Jev for title triage and grounded posting exclusions. The models and discovery budgets are set in [Rolewatch config](../server/rolewatch/config.py). After editing that file, run `docker compose up --build -d --wait` to rebuild the image used by the API and worker.

Rolewatch searches broadly even when you list preferred employers. The agent can search an employer’s website for individual postings after finding its careers page. Rolewatch checks supported ATS postings against the employer’s board and follows links from public web leads. Custom postings need quoted job evidence and a link path from the employer’s homepage or a careers index on the same host. Verified openings can appear when pay, eligibility, or the apply link is unknown.

When you click **Autofill profile**, Rolewatch sends the résumé’s extracted text, including any contact details, to the configured AI service to draft your profile. You can compare rewritten experience with original excerpts and edit the draft before saving it for job matching. AI screening sends the posting and your saved profile to the service. Search target suggestions send any instructions you enter and relevant profile details. During a full search, the AI planner can also see short excerpts from jobs you recently applied to or skipped, along with recognized skip categories. Provider calls can incur charges.

## Replay saved assessments

For changes to prompts, models, or screening rules, compare the changed matcher
with saved assessments on openings with a recorded application or skip. The summary
counts considered openings that would move out of the inbox and compares inbox
totals for skipped openings before and after the replay. To find individual skips
that would move in, look in `items` for rows with `label` set to `skip`,
`original_queue` set to `excluded`, and `current` set to `strong`, `plausible`,
or `needs_review`. Add `--current-brief` to replay with your current profile and
brief. Model replay can incur provider charges.

```sh
docker compose exec -T worker python -m rolewatch.matcher_replay
```

To compare two matcher versions, save a baseline before changing the matcher.
Then pass that report to the candidate replay.

```sh
docker compose exec -T worker python -m rolewatch.matcher_replay > baseline.json
docker compose exec -T worker python -m rolewatch.matcher_replay --baseline - < baseline.json > candidate.json
```

The comparison lists every assessment version from either report. With a
baseline, the candidate runs only for cases with a complete baseline screening
and the same posting, profile, and decision label. The report counts missing,
changed, and unavailable cases under `comparison.summary.by_status`. Each row
in `comparison.items` gives both outcomes. Use its `version` to find the
decision evidence in each run's `items`. Incomplete screenings show their
fallback decision and the failed or deferred steps.

Saved-history replay and Jev use the only workspace when exactly one exists.
Pass `--workspace WORKSPACE_ID` when the database has multiple workspaces.

The report includes decision evidence, elapsed time, and available usage.
Zero means no provider usage or cost. JSON `null` means a value is unavailable,
including total cost for cases that used a provider. Usage can be partial when
a call fails or a provider omits usage.

## Screening evaluation panel

For a reviewed change to screening rules, prompts, model inputs, or model choice,
run the [fixture panel](../server/tests/fixtures/screening_eval.json) against the base
and candidate commits. It uses synthetic postings and profiles and makes no
workspace or Exa requests. Use an evaluation key and run from the repository root.

```sh
# Run on the base commit, or download its report.json from the Model regression run.
uv run --locked --python 3.12 --directory server python -m rolewatch.matcher_replay \
  --fixtures tests/fixtures/screening_eval.json > baseline.json

# Run on the reviewed candidate branch.
uv run --locked --python 3.12 --directory server python -m rolewatch.matcher_replay \
  --fixtures tests/fixtures/screening_eval.json --baseline "$PWD/baseline.json" \
  --markdown "$PWD/screening-eval.md" > candidate.json
```

Set `OPENAI_API_KEY` for live screening or set `AI_GATEWAY_API_KEY` and add
`--engine jev` for standalone Jev exclusion decisions. Both paths use the same panel. Each run caps provider
attempts at 120 by default, including failed calls and confirmations. Use
`--max-calls` to set a different cap. Results record the commit, model, policy,
and panel digest. When changing fixtures, pass the same revised panel to both
runs using an absolute `--fixtures` path. The base revision needs to support
the fixture replay command before it can produce a baseline.

Review new false drops, missed confirmed conflicts, and changed evidence checks.
Each exclusion fixture lists the evidence it must cite. Every evidence group
needs a match, and each group can list alternative excerpts. A comparison can
report improvement only when at least one case goes from failing to passing.
The report marks incomplete comparisons as **inconclusive** and exits with
status 2. This includes provider failures and exhausted call budgets. A completed
paid run is advisory. Use the case IDs to inspect disagreements and add verified
failures to the panel. Keep private production postings and profiles out of the
repository and keep cases used for tuning out of a separate holdout comparison.

The **Model regression** workflow runs the panel on demand on trusted `main`.
It publishes the scorecard in the Actions summary and retains the JSON report.
Restrict the `model-regression` environment to `main` and use environment secrets
`ROLEWATCH_MODEL_CHECK_OPENAI_API_KEY` for live screening and
`ROLEWATCH_MODEL_CHECK_AI_GATEWAY_API_KEY` for Jev.

Choose `prompt-tests` to run the targeted live prompt tests in the same workflow,
or run them locally with `OPENAI_API_KEY`. They make paid model calls and need no database.

```sh
ROLEWATCH_TEST_LIVE_MODEL=1 uv run --locked --python 3.12 --directory server python -m pytest -q tests/model
```

## Regenerate the README diagram

Edit [the Mermaid source](rolewatch-flow.mmd) directly or paste it into the [Mermaid Live Editor](https://mermaid.live/). With Node.js 22.13 or later, run this from the repository root to regenerate the static image.

```sh
npx --yes --package @mermaid-js/mermaid-cli@12.2.0 mmdc \
  --input docs/rolewatch-flow.mmd --output docs/rolewatch-flow.svg \
  --backgroundColor transparent --svgId rolewatch-flow --no-font-embed
```

Commit the Mermaid source and generated SVG together.

## Develop and verify

Use Python 3.12 with [uv](https://docs.astral.sh/uv/) and Node.js 22. The unit lane needs no database. To run the database lane, set `ROLEWATCH_TEST_DB_URL` to a PostgreSQL database whose role can create and drop disposable test databases. The local [API docs](http://localhost:8039/docs) are available when Compose is running.

```sh
uv run --locked --python 3.12 --directory server ruff check .
uv run --locked --python 3.12 --directory server python -m pytest tests/unit
uv run --locked --python 3.12 --directory server python -m pytest tests/db
npm --prefix web ci
npm --prefix web run lint
npm --prefix web run format:check
npm --prefix web run build
```

Run `npm --prefix web run format` to apply Prettier to the frontend.

### Browser checks

Run Playwright against a disposable Compose instance. Set `ROLEWATCH_BROWSER_URL` to its web address (Compose defaults to port 3039). For the hosted browser tests, use `ROLEWATCH_TEST_PILOT_URL` for the invite-only WorkOS fixture, `ROLEWATCH_TEST_OPEN_SIGNUP_URL` for the open signup fixture with `UMAMI_WEBSITE_ID=fixture`, and `ROLEWATCH_TEST_UNCONFIGURED_URL` for the unconfigured Railway fixture.

For manual testing with the WorkOS fixture, sign in with `pilot@example.test` and
`Fixture password 74!`, or choose the test account on a social sign-in screen.

```sh
cd web
npx playwright install chromium
ROLEWATCH_BROWSER_URL=http://localhost:3039 npx playwright test
```

### Debug a browser failure

Playwright writes failure traces to `web/test-results/**/trace.zip`. Open the
failed GitHub Actions run and look under **Summary → Artifacts** for
`playwright-failure-traces`. CI keeps the artifact for seven days.

From `web/`, replace `RUN_ID` with the number at the end of the run URL.

```sh
gh run download RUN_ID --name playwright-failure-traces --dir data/ci-traces/RUN_ID
find data/ci-traces/RUN_ID -name trace.zip
npx playwright show-trace path/to/trace.zip
```

Open the archive for the failing test and inspect the failed action, page
snapshot, console, and network response. If the run has no trace, check the
browser job logs and reproduce the failing test locally with `--trace on`.
For example, run the inbox verdict tests from `web/` to capture the desktop
split view and the phone queue and details.

```sh
ROLEWATCH_BROWSER_URL=http://localhost:3039 npx playwright test tests/inbox.spec.ts --grep 'screening verdicts' --trace on
```

### Capture the inbox

Use the same capture command on the baseline and each design preview. It opens
the real app with fictional jobs and saves the desktop inbox, desktop
Applications, phone queue, and phone details under both browser color
preferences.

```sh
cd web
npx playwright install chromium
ROLEWATCH_BROWSER_URL=http://localhost:3039 node tests/capture-inbox.mjs data/inbox-review/baseline
```

Point `ROLEWATCH_BROWSER_URL` at the preview and give it a different output
directory for each comparison. Keep the browser, viewport, and font
environment the same across captures.

### Worker and discovery checks

The database suite includes a [synthetic worker replay](OBSERVABILITY.md#smoke-checks)
that verifies assessment restart, review acceptance, and application history.

For discovery changes, run `tests/db/test_discovery.py` and try a representative
search in a disposable workspace. When checking a screening decision, compare
the explanation with the posting evidence. Verify that openings stay visible
when eligibility or pay is unknown and that exclusions cite evidence of a conflict.

For production logs and worker health checks, see [Observability](OBSERVABILITY.md).
