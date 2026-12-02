# Rolewatch

Apply these rules when planning, implementing, or reviewing a change.

## Where to Start

See [the architecture](docs/ARCHITECTURE.md) for the web, API, and worker
boundaries.

- Inbox and settings UI live in `web/app/`. API behavior starts in
  `server/rolewatch/api.py`.
- Collection, discovery, and assessment start in `collector.py`, `discovery.py`,
  and `graph.py` under `server/rolewatch/`.
- Persistence and recovery start in `schema.sql`, `store.py`, and `worker.py`
  under `server/rolewatch/`.

## Design and Implementation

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
- Preserve saved application decisions during reassessment and the last known
  posting state after a failed source read. Keep API and worker access scoped
  to the correct workspace.

## Tests and Verification

- Run focused server tests for server changes. Use disposable pgvector Postgres
  for persistence and workspace isolation checks, and confirm those tests ran.
  Use the web build for frontend changes, Playwright for browser behavior, and
  synthetic replay for worker recovery. See the
  [README](README.md#develop-and-verify) and [CI workflow](.github/workflows/ci.yml).
- Add or extend a test when existing coverage would miss a meaningful regression
  or when required. Test observable behavior at the lowest layer that can catch
  the regression. Reuse setup and keep test state isolated.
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
  growth in a change meant to simplify the system or its tests.
