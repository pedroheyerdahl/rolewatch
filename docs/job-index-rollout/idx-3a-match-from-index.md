# idx-3a. Match from the index

| | |
|---|---|
| Pull request title | Starts with `idx-3a - ` |
| Batch | idx-3a, prompted alone after idx-3b to idx-3d and idx-4a and idx-4b have merged. Wave E, alongside AI workflow rollout 8a to 8d. |
| Starts after | idx-2 is merged, and AI workflow rollout block 7 is merged |
| Class | Behavior-changing, shadow only. Live runs and inboxes behave as on `main`. |
| Paid runs | Shadow comparison and embedding of the index, capped at \$10 |
| Needs the owner | Merge |

## Goal

Let a workspace run take its candidates from the index instead of searching the web: filter by structured facts, rank by similarity to the Search Brief, and hand the top candidates to today's title triage and screening. Run it in shadow next to per-user discovery and report the difference, so idx-5 can cut over on evidence.

## Read first

- `process_run`, `source_run`, and `board_title_filter` in `server/rolewatch/worker.py`, and `run_search_agent` in `server/rolewatch/discovery.py`.
- `stage_brief` and `STAGE_FIELDS` in `server/rolewatch/criteria.py`. The match step gets its own stage entry.
- `ingest_posting` and `version_posting` in `server/rolewatch/store.py`. Candidates enter the workspace through these, so saved decisions and the assessment version rules hold.
- The `title_triage` and `screening` targets in `server/rolewatch/evals/targets/`.
- [Evidence decides exclusions](../AI_WORKFLOWS.md#23-evidence-decides-exclusions).

## Build

1. **Embeddings.** Embed each opening's title and the first named number of characters of its description once, on first sight, with a step named `index_embedding` listed in `ai_steps`. Store vectors with pgvector in `rolewatch_index`. The model and dimension are named constants. Embedding is global work and binds the index workspace.
2. **Match step.** `server/rolewatch/index_match.py` with one function: the match projection of the brief and the run's window go in, ranked opening IDs come out. It filters in SQL to open openings first seen since the workspace's last completed match, excluding blocked employers and openings already decided in the workspace. It applies `check` from `server/rolewatch/eligibility.py` to each opening's stored board facts and drops the openings it excludes. It keeps openings whose facts are unstated or unread. It ranks by vector similarity to an embedding of the brief's target work and keeps the top `MATCH_CANDIDATES`, default 300.
3. **Into the workspace.** Candidates enter through `ingest_posting` with the opening's current version and its identity keys, so a candidate already in the workspace from a watched board is reused, not duplicated. Title triage then screening run unchanged.
4. **Title triage path.** Index candidates go through the same batching, batch cap, and failure handling as `board_title_filter`, by calling the function that owns them rather than a copy. Their title decisions are cached per workspace in one record for index candidates, keyed by the same context digest a board uses, alongside the per-board records in `sources.title_triage`. Factor the shared part out of `board_title_filter` if needed, without changing its behavior for boards.
5. **Shadow mode.** Behind `INDEX_MATCH_MODE` with values `off`, `shadow`, and `live`, default `off`. In `shadow`, a full search runs discovery as today and also runs the match step, then records which openings each path produced, which the other path missed, and what each cost. It also records the share of each path's candidates dropped by title triage and the share excluded by screening, by criterion, because the index sends far fewer clearly off-target titles than a board does. Shadow candidates are triaged and screened in a dry run that writes nothing to the inbox. The dry run is capped per workspace per day by a named constant.
6. **Eval target `index_match`.** A case is a saved brief and a frozen index snapshot with labeled openings from past decisions. It reports recall of applied and recommended openings in the top `MATCH_CANDIDATES`, and cost per run.

## Leave alone

- The screening graph and title triage prompts and schemas. This prompt calls them only.
- Discovery, which keeps running in every mode.
- Watched-board refresh in `source_run`.

## Done when

- A database test shows a candidate that already exists in the workspace is reused with its decisions preserved.
- A database test shows `shadow` mode leaves the inbox and `run_postings` exactly as `off` does.
- A test shows openings with unknown eligibility or pay pass the filter.
- A test shows index candidates are split by the title batch cap and that a failed batch passes its titles through, as on a board.
- The `index_match` panel replays in CI.
- The unit, database, and browser suites pass.

## Impact evidence

The `index_match` scorecard on the owner's brief and on a sample of workspaces, and one week of shadow comparisons: openings found by each path, found only by each, screened-visible openings from each, and cost per run for each.

## Owner actions

**Before merge**

- Give the agent evaluation keys for OpenAI and the embedding provider.

**After merge**

- Run Model regression on `main` with `check=record` and `target=index_match`, and commit the recording under `server/tests/fixtures/recordings/index_match/` unless it was recorded locally.

**At deploy**

- Install pgvector on the hosted database before the migration.
- Embed the existing index once. The pull request gives the command and its estimated cost.
- Set `INDEX_MATCH_MODE=shadow` on the worker. The rollback is `off`.

## Stop and report if

- Recall of applied openings in the top `MATCH_CANDIDATES` on the `index_match` panel is under 90%. Report recall at 300, 600, and 1,000.
