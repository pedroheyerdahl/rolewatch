# Rolewatch

Apply these rules when planning, implementing, or reviewing a change.

## Where to start

- Inbox and settings UI live in `web/app/`. API behavior belongs in `server/rolewatch/api.py` and the server code it calls.
- Collection, discovery, and assessment start in `collector.py`, `discovery.py`, and `graph.py` under `server/rolewatch/`.
- For persistence and recovery, start with `schema.sql`, `store.py`, and `worker.py` in `server/rolewatch/`. Read [the architecture](docs/ARCHITECTURE.md) for the boundaries between them.

## Design and implementation

- Trace the normal user flow and find the owning code before changing it. Choose the simplest coherent design that delivers the full behavior and preserves existing user data and supported workflows. Fix the cause in that path. Keep unrelated refactors out of scope.
- Give each behavior one owner. Reuse the existing path when it fits. When replacing a path, update its callers and remove superseded code, settings, and tests in the same change. Keep compatibility code only for supported data or callers that still need it.
- Add a file, layer, dependency, or setting only when a current requirement earns it. Skip speculative options and one-off patches in normal runtime code.
- In discovery and screening, use the agent to find and interpret ambiguous job evidence. Use deterministic code for structured facts, evidence validation, and explicit rules. Avoid growing regexes or hard-coded lists to infer meaning from free text.
- Preserve saved application decisions during reassessment and the last known posting state after a failed source read. Keep API and worker access scoped to the correct workspace.

## Tests and verification

- Run focused server tests for server changes. Use disposable pgvector Postgres for persistence and workspace isolation checks, and confirm those tests ran. Use the web build for frontend changes, Playwright for browser behavior, and synthetic replay for worker recovery. See the [README](README.md#develop-and-verify) and [CI workflow](.github/workflows/ci.yml).
- Add or extend a test when existing coverage would miss a meaningful regression or when required. Test observable behavior at the lowest layer that can catch the regression. Reuse setup and keep test state isolated.
- Verify the changed flow through its normal entry point. For a performance fix, measure the affected path under realistic conditions before and after.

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
