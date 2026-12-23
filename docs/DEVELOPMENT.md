# Rolewatch development guide

## Run locally

Copy `.env.example` to `.env` and set `OPENAI_API_KEY`. Add `EXA_API_KEY` for broader web discovery. Then start the app.

```sh
docker compose up --build -d --wait
```

Open the [Rolewatch workspace](http://localhost:3039/inbox) or [public landing page](http://localhost:3039). Docker Compose v2 runs `python -m rolewatch.pilot migrate` before starting the API and worker. The migration prepares the local workspace, which opens without sign-in. `docker compose down` stops the app and keeps the database volume.

Compose passes `AI_GATEWAY_API_KEY`, `ROLEWATCH_AI_FALLBACK`, and
`ROLEWATCH_EGRESS_PROXY_URL` to the worker. The local API makes OpenAI calls
directly. Leave the gateway key empty or set `ROLEWATCH_AI_FALLBACK=off` to
keep the worker's OpenAI calls direct. See [hosted setup](OPERATIONS.md#hosted-setup)
for the fallback behavior and accepted proxy formats. Supply a separate
`AI_GATEWAY_API_KEY` to the Jev evaluation process and keep it out of the
Compose environment.

For hosted WorkOS setup, see [the operations guide](OPERATIONS.md).

## Search and review jobs

Rolewatch searches for jobs you can do from your country of residence. Select remote, hybrid, on-site, or any combination in Search preferences. Leave the choices empty to search across arrangements. Select any target levels to break ties in Recommended. Openings at other or unclear levels can still appear. Pay preferences are optional. Rolewatch compares published base pay in your selected currency with your minimum. Verified openings with unclear eligibility or incomparable pay can still appear in the inbox.

1. Start with **Find your first roles** in the Job inbox or open **Settings → Profile**. With `OPENAI_API_KEY` set, import a PDF with selectable text, DOCX, or TXT file to fill work history, skills, education, certifications, and languages. Edit the populated fields and add anything missing, including specific skills you do not have.
2. Open **Search preferences** and ask AI to suggest role titles and responsibilities from your profile. Add an optional prompt to steer the results, then review and save your search targets. Save your country of residence and target responsibilities before your first search. Under **Companies to cover**, name companies you want to work for so source discovery finds and reads their careers pages; when it cannot, the list asks for the page. **Companies to avoid** hides an employer's jobs.
3. Return to the **Job inbox** to review matches as they arrive. If the first pass lets nothing through, the inbox names the setting that screened out the most jobs and links to it. Review each role's evidence, then **Mark applied** or **Skip**. Revisit decisions under **Applications**, **Screened out**, and **Skipped**. Open **Screening feedback** from **Screened out** or **Skipped** to see recorded reasons.

Rolewatch matches your preferences against the shared job index after each index refresh and right after you change your search preferences. The line at the top of the inbox says when matching last updated and when the job boards were last read; Admin's Matching passes tab lists each pass with its source issues. Every search checks the boards you gave for companies to cover and matches openings from the shared job index. Named companies without a source in the index go to source discovery, and the crawl then reads the sources it finds like any other.

### Model assessment and discovery

Rolewatch requires `OPENAI_API_KEY` for résumé import, search suggestions, and screening. Set `EXA_API_KEY` and a positive `SOURCE_DISCOVERY_DAILY_USD` in `.env` to let source discovery look for new boards and careers sites, including the pages of companies to cover. Discovery stays off while that budget is empty. Screening research needs only `EXA_API_KEY`. The models and budgets are set in [Rolewatch config](../server/rolewatch/config.py). After editing that file, run `docker compose up --build -d --wait` to rebuild the image used by the API and worker.

Rolewatch matches the whole job index even when you list companies to cover; covering a company only makes source discovery look up its careers page first. Verified openings can appear when pay, eligibility, or the apply link is unknown.

When you click **Autofill profile**, Rolewatch sends the résumé’s extracted text, including any contact details, to the configured AI service to draft your profile. You can compare rewritten experience with original excerpts and edit the draft before saving it for job matching. AI screening sends the posting and your saved profile to the service. Search target suggestions send any instructions you enter and relevant profile details. Provider calls can incur charges.

## Replay saved assessments

The screening target uses the last saved automatic assessment before each
recorded application or skip. It compares the posting and profile from the
assessment, with the application or skip as a weak label. Pass
`--current-brief` to evaluate the same postings with the current profile and
Search Brief. Use `--workspace WORKSPACE_ID` if the database has more than one
workspace. Live calls count toward the selected workspace's provider limits.

The cases are workspace data, so the runner writes them only under the ignored
`data/evals/` directory. Run it from the repository root against the Compose
database, with `OPENAI_API_KEY` set for live calls:

```sh
export DATABASE_URL=postgresql://rolewatch:rolewatch@127.0.0.1:55432/rolewatch
uv run --locked --python 3.12 --directory server python -m rolewatch.evals screening \
  --max-usd 1 --out "$PWD/data/evals/baseline.json"
uv run --locked --python 3.12 --directory server python -m rolewatch.evals screening \
  --max-usd 1 --baseline "$PWD/data/evals/baseline.json" --out "$PWD/data/evals/candidate.json"
```

The candidate runs only when the baseline has a complete result with the same
input digest and label. The report shows which considered openings would be
excluded and which skipped openings would enter the inbox. Use
`comparison.changed_cases` to find changed, missing, or unavailable cases.

## Screening evaluation panel

Run the [synthetic panel](../server/tests/fixtures/screening_eval.json) from the
repository root, once on the baseline checkout and once on the candidate. Give both
arms the same dataset and a shared cache so that identical provider requests get
identical replies.

```sh
uv run --locked --python 3.12 --directory server python -m rolewatch.evals screening \
  --dataset tests/fixtures/screening_eval.json --max-usd 1 \
  --cache "$PWD/data/evals/cache/screening" --out "$PWD/baseline.json"

# On the candidate checkout:
uv run --locked --python 3.12 --directory server python -m rolewatch.evals screening \
  --dataset tests/fixtures/screening_eval.json --max-usd 1 \
  --cache "$PWD/data/evals/cache/screening" --baseline "$PWD/baseline.json" \
  --out "$PWD/candidate.json" --markdown "$PWD/screening-eval.md"
```

The same target runs the challenge set (`tests/fixtures/screening_challenge.json`)
and the incident set (`tests/fixtures/posting_facts_eval.json`). `eligibility_check`
scores `check` alone on the incident set's expected facts, with no provider call.

For a location change, start with the paired [location cases](../server/tests/fixtures/screening_location.json).
They include the raw board fields, a search from Brazil, and examples that must stay visible.
CI replays one saved reply per distinct provider request. The location request includes the board labels. Neither the posting nor its board needs to be live. Use a separate
per-case recording for independent repeats.

```sh
cd server
python -m rolewatch.evals screening --dataset tests/fixtures/screening_location.json \
  --replay tests/fixtures/recordings/screening_location \
  --baseline tests/fixtures/recordings/screening_location/report.json --out ../data/evals/location-replay.json
```

For a policy change, also run the [private decision set](AI_WORKFLOWS.md#74-datasets-and-references)
on both revisions with the same frozen snapshot and shared reply cache. The report measures
the location filter before ranking after the shared location reads settle.
A screening that exits early still pays for any missing description read needed to measure the index.
The benchmark includes detail facts for remote roles where matching requests application restrictions. Later screening
can see more evidence, including form answers, employer research and fit. Check `comparison.regressions` for individual
losses even if aggregate counts are unchanged. The index check does not simulate the ranking cut.
Repeat borderline cases with independent provider reads before promotion. Screening rejects
a repeated case when its outcome, location verdict, pre-ranking decision, exclusion
criterion or handling of a required flag changes across successful reads. The report lists the IDs in
`quality.unstable_decisions`. An incomplete run cannot establish agreement.

A decision baseline must include the location check before ranking. For an older revision
that lacks this measurement, use the evaluator compatible with its location key format.
The example uses the evaluator from `381b6bd8a` with the pre-change runtime. From the candidate checkout, with a frozen snapshot at
`data/evals/screening-decisions` and its shared reply cache at `data/evals/replies`,
run the following offline comparison. Missing replies make the result incomplete.

```sh
base=$(git rev-parse origin/main)
arm=$(mktemp -d "$PWD/data/evals/base.XXXXXXXX")
python="$PWD/server/.venv/bin/python"
git archive "$base" server/rolewatch | tar -x -C "$arm"
git archive 381b6bd8a server/rolewatch/evals | tar -x -C "$arm"
mkdir -p "$arm/data/evals"
cp -R data/evals/screening-decisions data/evals/replies "$arm/data/evals/"
(
  cd "$arm/server" || exit 1
  GITHUB_SHA="$base" "$python" -m rolewatch.evals screening \
    --dataset ../data/evals/screening-decisions --replay ../data/evals/replies \
    --out ../data/evals/baseline.json
) && (
  cd server || exit 1
  "$python" -m rolewatch.evals screening --dataset ../data/evals/screening-decisions \
    --replay ../data/evals/replies --baseline "$arm/data/evals/baseline.json" \
    --out ../data/evals/candidate.json --markdown ../data/evals/candidate.md
)
```

A replay exits with status 2 for changed cases as well as incomplete coverage.
The screening CLI also exits with status 2 for decision regressions or inconsistent repeats.
Check coverage first, then review the individual changes and the gate verdict.

`description_facts` also runs the location benchmark: 259 production and enriched
postings with corrected work-option labels, read by the location step alone. The
labels are committed (`rolewatch/location_bench_labels.json`). Use
`quote_span` character offsets into the pinned description to cite private
posting evidence. The text digest covers both the title and the description.
Build the panel from the index into `data/evals/`
on a machine with a restore or the production index, then run it live after a
change to the location prompt, model, or grounding. The runner treats the panel as
private, so it needs `--max-usd` and keeps the report, recordings, and cache under
`data/evals/`. Compare the missed and wrong
work options and the cost per posting with the last run:

```sh
uv run --locked --python 3.12 --directory server python -m rolewatch.evals.location_bench \
  --build "$PWD/data/evals/location-bench.json"
uv run --locked --python 3.12 --directory server python -m rolewatch.evals description_facts \
  --dataset "$PWD/data/evals/location-bench.json" --max-usd 1 --out "$PWD/data/evals/location.json"
```

Use the evaluation `OPENAI_API_KEY` for live screening. The panel never
queries the workspace. Evals and the dataset builders read `EXA_API_KEY` like
any other code, so keep the separate "rolewatch-evals" Exa key there in your
local `.env` and cloud environment, and keep the production key only on
Railway. Exa enforces a spending cap on a key only when one is assigned to that
key in the dashboard, and the eval key has none, so `--max-usd` is the cap that
stops a run.
A run searches the same employer headquarters request once, as production does
for a company. Other Exa steps, such as source discovery, pay for every search.
Screening on a fixture file caps attempts at 120 unless `--max-calls` is set.
Other runs have no call cap, and `--max-usd`, which reserves worst-case cost
before dispatch, is the guard.
`--set module.CONSTANT=value` overrides a parameter from the target's steps.
`--repeat N` reruns every case on a recording or a live run. A reply cache
serves every run the same reply, so it refuses repeats. Replay defaults to the
route saved with the recording.

Review false drops, missed confirmed conflicts, and expected evidence. Every
exclusion evidence group needs a match, with any one of its alternatives
accepted. Incomplete comparisons exit with status 2. Production cost and
latency include recorded production calls at their saved values. The report
lists evaluation spend separately and shows judge calls in the per-step
measurements. JSON `null` indicates an unavailable measurement. A fixture
scorecard gives a component verdict. Screening promotion also needs the
[traffic and adjudication evidence](AI_WORKFLOWS.md#76-impact-gate)
supplied as JSON through `--promotion-evidence`. Include the predeclared
`thresholds`, the `adjudicated_quality` counts (`case_count`, `primary_before`,
`primary_after`, `secondary_before`, `secondary_after`), and the full-traffic
`traffic_cost_before` and `traffic_cost_after` per event. Report overall live
p95 in `live_p95_before` and `live_p95_after` and p95 on the same retained
postings in `live_retained_p95_before` and `live_retained_p95_after`. Set
`challenge_complete` and `feature_review_complete` once the reviews are
complete. List any `new_challenge_failures`, `lost_warranted_questions`, and
`lost_supported_recommendations` by case ID.

The **Model regression** workflow runs on trusted `main`. For `panel` and
`record`, set `target` and optionally set `dataset` to a JSON fixture path
relative to `server/` that matches `^tests/fixtures/[A-Za-z0-9_/-]+\.json$`.
Leave `dataset` empty to use the target's default. The workflow uses
`tests/fixtures/screening_eval.json` for `screening` when the dataset is empty.
Set `overrides` to space-separated `module.CONSTANT=value` pairs to pass each
one as `--set`. Use the `model-regression` environment secrets
`ROLEWATCH_MODEL_CHECK_OPENAI_API_KEY` and
`ROLEWATCH_MODEL_CHECK_AI_GATEWAY_API_KEY`. Choose `prompt-tests` for the
targeted paid prompt tests.

```sh
ROLEWATCH_TEST_LIVE_MODEL=1 uv run --locked --python 3.12 --directory server python -m pytest -q tests/model
```

Choose `record` to record a synthetic panel with a $1 cap and a 2 MB limit on
recorded replies. Download the `evaluation-recording-<target>`
artifact and commit it under `server/tests/fixtures/recordings/<name>/`.
The separate report artifact is named `evaluation-report-<target>`.
CI reads the target and relative dataset path from each committed report and
replays the panel against that report without provider keys. A changed case or
missing reply fails replay. Keep `recording.json` with the replies so
`--replay` can restore provider settings when run without a baseline.

A recording can hold cases that already fail, and comparing a replay with its
own recording never shows them. `server/tests/fixtures/recordings/known_misses.json`
lists each accepted failing case by recording, with the reason and the owner.
CI fails when a case outside the list fails, and when a listed case passes, so
remove a case from the list in the change that fixes it.

A change to a step's prompt, schema, model or other digested constant fails the
build until the committed digests match. From `server/`, run
`python -m rolewatch.ai_steps --write` to regenerate
`tests/fixtures/ai_step_digests.json`.

From `server/`, run `python -m rolewatch.evals --affected` to compare the
committed step digests with each recording and see its re-recording command.
CI prints the same list as a warning.
If replay completes every case with the same recorded calls, run
`python -m rolewatch.evals <target> --replay <recording-dir> --rewrite-report`
to refresh the results and step digests while keeping the recording's timings.

The skill analysis panel uses fixed batches of four postings. The runner
rejects `--set application_stats.BATCH_SIZE=...` for this panel.

## Regenerate the README diagram

Edit [the Mermaid source](rolewatch-flow.mmd) directly or paste it into the [Mermaid Live Editor](https://mermaid.live/). With Node.js 22.13 or later, run this from the repository root to regenerate the static image.

```sh
npx --yes --package @mermaid-js/mermaid-cli@12.2.0 mmdc \
  --input docs/rolewatch-flow.mmd --output docs/rolewatch-flow.svg \
  --backgroundColor transparent --svgId rolewatch-flow --no-font-embed
```

Commit the Mermaid source and generated SVG together.

## Develop and verify

Use Python 3.12 with [uv](https://docs.astral.sh/uv/) and Node.js 22. The unit lane needs no database. For the database lane, point `ROLEWATCH_TEST_DB_URL` at PostgreSQL with pgvector and `halfvec` support. The test role needs permission to create and drop disposable databases and install the `vector` extension in them. The Compose `db` service provides this setup. The local [API docs](http://localhost:8039/docs) are available when Compose is running.

```sh
uv run --locked --python 3.12 --directory server ruff check .
uv run --locked --python 3.12 --directory server vulture
uv run --locked --python 3.12 --directory server deptry .
uv run --locked --python 3.12 --directory server lint-imports
uv run --locked --python 3.12 --directory server python -m pytest tests/unit
uv run --locked --python 3.12 --directory server python -m pytest tests/db -n auto
npm --prefix web ci
npm --prefix web run lint
npm --prefix web run format:check
npm --prefix web run knip
npm --prefix web run build
```

Run `npm --prefix web run format` to apply Prettier to the frontend.
For a standalone TypeScript check, run `npm --prefix web run typecheck`. It generates Next.js route types before running TypeScript.

The structure checks fail on new problems only:

- `vulture` reports unused code. Names that stay on purpose are listed in `server/vulture_allowlist.py`. Delete a line there when its code goes.
- `deptry` reports imports that are not declared in `server/pyproject.toml`.
- `lint-imports` keeps eval code out of the API and worker. Its contract is in `server/pyproject.toml`.
- `knip` reports unused web files, exports and packages.
- Ruff's complexity limit is 15. The functions already above it carry `# noqa: C901` until they are split.

Each pull request's CI summary shows its net lines for code, tests, docs and lockfiles.

The web's types for the job and workspace routes are generated from the response models in `server/rolewatch/api_responses.py`. After changing one, run `npm run api-schema` in `web/` and commit `lib/api-schema.json` and `lib/api-types.ts`; a server test and the web lint job fail when they are stale. Text a person reads goes over the API as codes and data, and the web words it from its catalogs.

Every pull request needs a completed review cycle, which the `review-cycle` check verifies. Claude Code and Codex sessions hand out its steps through hooks. On a new machine, run `python3 .claude/hooks/review_cycle.py install` once for Claude Code, and again after that script changes. The cloud environment's setup script runs it for each session.

### Browser checks

Run Playwright against a disposable Compose instance. Set `ROLEWATCH_BROWSER_URL` to its web address (Compose defaults to port 3039). For the hosted browser tests, use `ROLEWATCH_TEST_PILOT_URL` for the WorkOS fixture with `UMAMI_WEBSITE_ID=fixture` and Cloudflare's Turnstile test keys, and `ROLEWATCH_TEST_UNCONFIGURED_URL` for the unconfigured Railway fixture.

For manual testing with the WorkOS fixture, sign in with `pilot@example.test` and
`Fixture password 74!`, or choose the test account on a social sign-in screen.

```sh
cd web
npx playwright install chromium firefox webkit
ROLEWATCH_BROWSER_URL=http://localhost:3039 npx playwright test
```

### Debug a browser failure

Playwright writes failure traces to `web/test-results/**/trace.zip`. Open the
failed GitHub Actions run and look under **Summary → Artifacts** for
`playwright-failure-traces-1` or `-2`, one per browser shard. CI keeps
the artifacts for seven days.

From `web/`, replace `RUN_ID` with the number at the end of the run URL.

```sh
gh run download RUN_ID --pattern 'playwright-failure-traces-*' --dir data/ci-traces/RUN_ID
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

- Compare the long title with unknown pay and eligibility in the queue and the
  selected Submitted application in the desktop captures.
- Walk through a populated inbox, an empty inbox, a detail load failure, and
  a matching pass that stops after returning partial results. Check that the
  available matches and their screening evidence remain easy to find. Open
  the original posting, mark a job applied, then check Skip and Restore.
- Check first paint with the system theme and reload with a saved appearance
  preference. Inspect keyboard focus, hover, and selection in both themes.

### Worker and matching checks

The database suite includes a [synthetic worker replay](OBSERVABILITY.md#smoke-checks)
that verifies assessment restart, policy rechecks, and application history.

For matching changes, run `tests/db/test_index_matching.py` and try a representative
search in a disposable workspace. For embedding and ranking changes, run
`tests/db/test_index_ranking.py`. When checking a screening decision, compare
the explanation with the posting evidence. Verify that openings stay visible
when eligibility or pay is unknown and that exclusions cite evidence of a conflict.

For production logs and worker health checks, see [Observability](OBSERVABILITY.md).
