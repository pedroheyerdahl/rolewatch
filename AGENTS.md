# Rolewatch

Apply these rules when planning, implementing, or reviewing a change.

## Where to start

- Inbox and settings UI live in `web/app/`. API behavior belongs in `server/rolewatch/api.py` and the server code it calls.
- Collection, discovery, and assessment start in `collector.py`, `discovery.py`, and `graph.py` under `server/rolewatch/`.
- For persistence and recovery, start with `schema.sql`, `store.py`, and `worker.py` in `server/rolewatch/`. Read [the architecture](docs/ARCHITECTURE.md) for the boundaries between them.

## Design and implementation

- Trace the normal user flow and find the owning code before changing it. Choose the simplest coherent design that delivers the full behavior and preserves existing user data and supported workflows. Fix the cause in that path. Keep unrelated refactors out of scope.
- Give each behavior one owner. Reuse the existing path when it fits. When replacing a path, update its callers and remove superseded code, settings, and tests in the same change. Keep compatibility code only for supported data or callers that still need it.
- Keep related code together. Add a file, layer, dependency, or setting only when a current requirement earns it. A split should clarify ownership, provide a useful test boundary, or make the behavior easier to follow. Skip pass-through wrappers, speculative options, and one-off patches in normal runtime code.
- In discovery and screening, use the agent to find and interpret ambiguous job evidence. Use deterministic code for structured facts, evidence validation, and explicit rules. Avoid growing regexes or hard-coded lists to infer meaning from free text.
- Preserve saved application decisions during reassessment and the last known posting state after a failed source read. Keep API and worker access scoped to the correct workspace.

## Tests and verification

- Run focused server tests for server changes. Use disposable pgvector Postgres for persistence and workspace isolation checks, and confirm those tests ran. Use the web build for frontend changes, Playwright for browser behavior, and synthetic replay for worker recovery. See the [README](README.md#develop-and-verify) and [CI workflow](.github/workflows/ci.yml).
- Add or extend a test when existing coverage would miss a meaningful regression or when required. Test observable behavior at the lowest layer that can catch the regression. Reuse setup and keep test state isolated.
- Verify the changed flow through its normal entry point. For a performance fix, measure the affected path under realistic conditions before and after.

## Code review rules

- Review the resulting code and its callers before handing off. Treat avoidable complexity as a finding even when the code works. Account for new files and layers, look for replaced paths left behind, and explain any net growth in a change meant to simplify the system or its tests.
- Check for functional regressions, security issues, and meaningful performance regressions. Ground each finding in a reachable path or realistic workload, explain the impact, and suggest the simplest fix that preserves required behavior.
