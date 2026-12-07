# idx-5. Cutover

| | |
|---|---|
| Pull request title | Starts with `idx-5 - ` |
| Batch | idx-5, alone. Wave F. |
| Starts after | idx-4 is merged, AI workflow rollout 7 is merged, and idx-3a has run in shadow for at least four weeks |
| Class | Behavior-changing |
| Paid runs | Final shadow comparison, capped at \$10 |
| Needs the owner | The gate decision |

## Goal

Make the index the only way runs find openings and remove per-user discovery, its settings, and its benchmarks in the same change.

## Read first

- The shadow comparisons from idx-3a and the `user_finds` scorecards from idx-2b.
- `server/rolewatch/discovery.py`, `discovery_leads.py`, `preferred.py`, `jobgether.py`, the Hacker News fetch, `DISCOVERY_MAX_*` in `config.py`, and the `discovery_run`, `discovery_planner`, and `preferred_selection` targets and recordings.
- [AGENTS.md](../../AGENTS.md) on replacing a path: callers updated, superseded code, settings, and tests removed together.

## Build

1. **Gate.** Cut over only when, for each of the last four weeks, the index holds at least 95% of the openings per-user discovery verified, and shadow runs found at least as many screened-visible openings at lower cost per run. Otherwise stop and report.
2. **Switch.** `INDEX_MATCH_MODE` defaults to `live`. Full searches and scheduled runs run the match step and watched-board refresh. Remove the `shadow` and `off` modes.
3. **Remove.** Delete the per-user planner, its prompts, Exa search budget, Jobgether and Hacker News lead paths (their sources move into the registry if idx-4a has not already added them), preferred-employer selection, `DISCOVERY_MAX_*`, the writes to `discovery_leads`, the related eval targets and recordings, and their tests. A preferred company becomes a registry source: adding one in Settings registers its careers source.
4. **Docs.** Rewrite discovery in [the architecture](../ARCHITECTURE.md) and [AI workflows](../AI_WORKFLOWS.md) sections 3 and 5 to describe the index, the crawl, the source discovery agent, and the match step. Move any measurement a standing decision cites into those sections.

## Leave alone

- Watched boards, which users still add and which the crawl reads.
- Screening.

## Done when

- `rg -n "run_search_agent|DISCOVERY_MAX" server web` returns nothing, and no code path writes `discovery_leads`.
- A full search on a restored database completes through the match step only.
- The unit, database, and browser suites pass.

## Impact evidence

The four weekly gate figures, the final shadow comparison, and the change in provider spend per run.

## Owner actions

**Before merge**

- Decide from the gate figures.

**After merge**

- None.

**At deploy**

- Remove the environment variables the pull request lists as no longer read.
- The rollback is redeploying the previous release. For that reason `discovery_leads` is dropped by a separate migration in the next pull request with this prefix, after a week live. Export the table first if its history is wanted.

## Stop and report if

- Any of the four weeks misses the gate.
