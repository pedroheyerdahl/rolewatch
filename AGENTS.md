# Rolewatch

Apply these rules when planning, implementing, or reviewing a change.

## Where to Start

See [the architecture](docs/ARCHITECTURE.md) for service boundaries. For hosted
deploys, migrations, backfills, or restores, read
[the operations guide](docs/OPERATIONS.md). To read production data, use
`ops/prod-sql.sh` ([production read-only SQL](docs/OPERATIONS.md#production-read-only-sql)).

Before changing a model call, prompt, provider, or benchmark, read
[AI workflows](docs/AI_WORKFLOWS.md) for the step’s contract and the evidence
a change needs before it merges.

Read [Product context](PRODUCT.md) for who Rolewatch serves and how it helps
them. For changes to the web interface, read [Frontend design](DESIGN.md).

- Web routes live in `web/app/`. Shared web UI and helpers live in
  `web/components/` and `web/lib/`. API behavior starts in
  `server/rolewatch/api.py` and its `api_*.py` routes.
- Collection, the shared job index, matching, and assessment start in
  `collector.py`, `index_crawl.py`, `index_cascade.py`, and `graph.py` under
  `server/rolewatch/`.
- Persistence and recovery start in `server/rolewatch/store.py` and
  `server/rolewatch/worker.py`. A workspace's jobs are in `job_store.py`, its
  account and profile in `workspace_store.py`, and the index in `index_*.py`. Workspace data shares one set of tables with
  composite keys and PostgreSQL row-level security. Use `store.db()` inside
  the bound workspace and `store.db(control=True)` for authorized database-wide
  work. Prepare databases with `python -m rolewatch.pilot migrate`.
  A fresh database gets `server/rolewatch/baseline.sql` (schema 78); later
  upgrades append to `MIGRATIONS` in `migrations.py`, numbered main's last + 1.
  Never edit the baseline, and keep one-time data repairs out of `MIGRATIONS`.

Delegate read-only searching and file reading to the Haiku helpers in
`.claude/agents/` (`Explore`, `reader`). Keep writing, review, and judgment
on the main model.

## Design and Implementation

- For UI changes, identify which screen owns the behavior. Reuse its state,
  controls, and shared style roles. Give a new file a clear responsibility
  and verify the affected behavior in the browser.
- Trace the normal user flow and fix the cause in the owning code. Choose the
  simplest design that preserves required behavior and existing user data. Keep
  unrelated refactors out of scope and one-off repairs out of runtime code.
- Give each behavior one owner. Reuse the existing path when it fits. When
  replacing a path, update its callers and remove superseded code, settings,
  and tests in the same change. Keep compatibility code only while supported
  data or callers need it. Add layers or options only for a current requirement.
- In discovery and screening, use the agent to find and interpret ambiguous job
  evidence. Use deterministic code for structured facts, evidence validation,
  and explicit rules. Avoid growing regexes or hard-coded lists to infer meaning
  from free text.
- Keep verified openings visible when eligibility, pay, or qualifications are
  unknown. Require evidence of a conflict before screening out an opening.
  Unknown means the posting leaves it open, never that our reader failed: a
  location no rule can place is held out of the inbox and alerted, so the
  reader gets fixed instead of the inbox showing the failure as uncertain.
- Preserve saved application decisions during reassessment and the last known
  posting state after a failed source read. Keep API and worker access scoped
  to the correct workspace.

## Tests and Verification

- Add a test when existing coverage would miss a required behavior or a
  concrete regression. Extend or parameterize the closest case when it
  shares the setup and expected behavior.
- Test at the lowest layer that can catch the failure. Keep `server/tests/unit/`
  free of database and network access. Use `server/tests/db/` for PostgreSQL
  behavior, with the shared rollback fixture by default and disposable databases
  for tests that need real commits or multiple connections. Use Playwright for
  browser behavior and flows that need the full web stack.
- Place cases next to related coverage and name them for the behavior they
  protect. Reuse existing fixtures and keep case-specific setup near the test.
  Split independent behaviors so each failure identifies what broke.
- When moving tests or merging upstream changes, preserve distinct coverage
  in the owning suite and adapt it to the current fixtures. Remove duplicate
  checks and tests for behavior the product has retired.
- Run focused server tests for server changes. Confirm PostgreSQL tests ran
  when verifying persistence or workspace isolation. Use the web build for
  frontend changes, Playwright for browser behavior, and synthetic replay for
  worker recovery. See the [README](README.md#develop-and-verify) and
  [CI workflow](.github/workflows/ci.yml).
- For a failed browser check in CI, inspect the
  [Playwright trace from that run](docs/DEVELOPMENT.md#debug-a-browser-failure).
- Verify the changed flow through its normal entry point. For a performance fix,
  measure the affected path under realistic conditions before and after.

## Code Review Rules

- Make simplicity and clarity the primary design criteria. Treat avoidable
  complexity as a finding even when the code works. Flag abstractions,
  dependencies, configuration, duplicate paths, and retained legacy code that
  materially increase what someone has to understand, test, or maintain
  without serving a current requirement.

- Scrutinize new files and folders. Keep closely related code together. Flag
  single-use wrappers, pass-through modules, and directory layers that make a
  reader open more files to follow one behavior. A split should earn its place
  through a clear responsibility, a useful test boundary, or easier navigation.

- Require evidence and meaningful impact for every finding. For a suspected
  edge case, show how it can arise through a supported input, a reachable code
  path, or a realistic operating condition. Skip speculative scenarios,
  marginal improvements, style preferences, and unrelated cleanup.

- Always check for functional regressions, security issues, and meaningful
  performance regressions under realistic workloads. Read the surrounding
  code before proposing a fix. Explain the concrete cost and suggest the
  simplest change that preserves required behavior. Accept added complexity
  when it serves a concrete requirement or addresses a demonstrated risk.

- Apply these checks to your own changes before handing off. Explain any net
  growth in a change meant to simplify the system or its tests. For test
  restructures, account for file moves against the current base and identify
  the coverage or isolation that justifies any growth.
