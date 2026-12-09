# idx-3a. Relevance ranking and the matching bench

| | |
|---|---|
| Pull request title | Starts with `idx-3a - ` |
| Batch | idx-3. Runs beside idx-4a, idx-4b, and idx-4c. |
| Starts after | idx-2 is merged |
| Class | Neutral for users. Embeddings and a bench, with no caller in runs. |
| Paid runs | Embedding the index and the ranking comparison, capped at \$5 |
| Needs the owner | Merge |

## Goal

Build the relevance stage of the [matching cascade](matching-design.md) and the bench that measures every stage of it. Embed each posting version once for every workspace, rank the index against a Search Brief, and measure on the owner's applied openings whether a lexical leg or one query vector per target title should join the dense baseline. Nothing here filters, screens, or touches a run. idx-5 builds the cascade on top.

## Read first

- [Matching design](matching-design.md), especially relevance ranking and evaluation per stage.
- The paused branch `idx-3a-match-from-index` on origin. Commit `a9e1bf86` holds the embedding provider function `invoke_embedding` in `paid_usage.py`, the embeddings table and its migration, `embed_openings`, and the `embed` CLI in `index_match.py`. Commit `7b465812` adds location columns that re-derive screening's rules. Its measurements are in the matching design.
- `stage_brief` and `STAGE_FIELDS` in `server/rolewatch/criteria.py`. The match step gets its own stage entry.
- The eval target interface in `server/rolewatch/evals/` and [the benchmark process](../AI_WORKFLOWS.md#7-benchmark-process).

## Build

1. **Start from the draft.** Branch `idx-3a-relevance-ranking` from `main` and bring over from `a9e1bf86` only the embedding provider function, the embeddings table and its migration with its `MIGRATIONS` entry, `embed_openings`, and the `embed` CLI. Leave out `7b465812`, the shadow wiring, and every change to `worker.py` and `graph.py`. idx-5 rebuilds the run wiring from that history.
2. **Embeddings.** One vector per posting version, written by the crawl after a version is saved, with step `index_embedding` listed in `ai_steps`. The model, dimension, and the number of description characters are named constants, and the character count is chosen by measurement: the bench reports recall at the current count, half, and double, and the smallest count that loses no recall at 1,000 is kept, so each embedding sends the least text that holds quality. Global work binds the index workspace.
3. **Ranking.** `rank(brief, limit, opening_ids=None)` in `server/rolewatch/index_match.py` returns opening IDs with their scores, best first, over open openings or the given subset. Its engine constant `RANKING_ENGINE` selects one of:
   - `dense`: cosine similarity to one embedding of the brief's target work. The default.
   - `dense_per_title`: the best similarity over one embedding per target title.
   - `fused`: reciprocal rank fusion of the dense ranking with Postgres full-text search, `simple` configuration, over the title and the embedded description characters, queried with the brief's titles and skills. `RRF_K`, default 60, is a named constant. The text search column and its index are added only if this engine is adopted.
4. **Eval target `index_match`.** A case is a saved brief, the IDs of the open openings in a frozen index snapshot, and its positives and negatives as defined in the matching design. `run` ranks the snapshot and reports, for each engine, recall at depths 300, 600, 1,000, 2,000, and 5,000 with a Wilson 95% interval, positives by rank, and query latency. The report has a slot for each later stage boundary, which idx-5 fills. The private dataset is built by `python -m rolewatch.evals.targets.index_match --build DIR` from a restored database and stays under `data/evals/`. A committed synthetic panel of about 20 openings and two briefs replays in CI.

## Leave alone

- Runs, the worker, title triage, and screening.
- Filtering of any kind. `check` on posting facts is idx-5's stage.

## Done when

- A unit test on the synthetic panel shows each engine's ordering and that a fused ranking includes an opening only the text search finds.
- The `index_match` panel replays in CI.
- The unit and database suites pass.

## Impact evidence

The `index_match` scorecard on the owner's brief, for every engine, with recall at each depth and its interval. State whether each candidate engine passes its gate from the matching design, recorded in the pull request before the run: fused or per-title recall at 1,000 at least 3 points above `dense`, with no loss at 300. Adopt an engine that passes by changing `RANKING_ENGINE`, and keep the others selectable.

## Owner actions

**Before merge**

- Give the agent the OpenAI evaluation key.

**After merge**

- Run Model regression on `main` with `check=record` and `target=index_match`, and commit the recording under `server/tests/fixtures/recordings/index_match/` unless it was recorded locally.

**At deploy**

- Install pgvector on the hosted database before the migration.
- Embed the existing index once. The pull request gives the command and its estimated cost.
- The rollback is reverting the pull request. Nothing reads the embeddings yet.

## Stop and report if

- No engine comes within the noise of the draft's dense result at 1,000: 40% with no filter, or 53% over the openings `check` does not exclude on board facts alone, measured by passing that subset to `rank`. With about 80 positives each figure carries roughly ten points either way, so a result within that of the draft is reported, not a stop. The cascade checks facts before the cut, so the filtered figure is the one that predicts matching. A real shortfall points at the brief projection or the embedding text, not the engine.
