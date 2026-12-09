# idx-5. Match cascade in shadow

| | |
|---|---|
| Pull request title | Starts with `idx-5 - ` |
| Batch | idx-5, alone. |
| Starts after | idx-3a and idx-4c are merged. It does not wait for idx-4a, idx-4b, or AI block 7. |
| Class | Behavior-changing, shadow only. Live runs and inboxes behave as on `main`. |
| Paid runs | Shadow dry runs and the bench, capped at \$15 |
| Needs the owner | Merge |

## Goal

Let a workspace run take its candidates from the index through the [matching cascade](matching-design.md): rank the index against the brief, apply `check` to each candidate's saved facts in ranked pages, cut to the screening budget, and hand the candidates to the screening funnel. Run it in shadow next to per-user discovery until there is enough evidence for idx-6 to cut over.

## Read first

- [Matching design](matching-design.md), all of it.
- `rank` and the `index_match` target from idx-3a, the facts saved by idx-4c, and `check` in `server/rolewatch/eligibility.py`.
- `process_run`, `source_run`, and `board_title_filter` in `server/rolewatch/worker.py`, and `run_search_agent` in `server/rolewatch/discovery.py`.
- `ingest_posting` and `version_posting` in `server/rolewatch/store.py`. Candidates enter the workspace through these, so saved decisions and the assessment version rules hold.
- Commit `a9e1bf86` on the paused branch `idx-3a-match-from-index` on origin: its `index_matches` table, shadow dry run, and `shadow_report` are the starting point for build steps 5 and 6.

## Build

1. **Match step.** `match(workspace, brief, settings)` in `server/rolewatch/index_match.py` returns candidate opening IDs. It ranks the open openings the workspace has not decided with idx-3a's `rank`, reads them in pages of `MATCH_PAGE`, computes each one's facts by merging its board facts with its saved facts, and keeps those `check` lets continue. Openings with unstated or unread facts continue. Live matching stops when `MATCH_CANDIDATES` openings pass or the ranking ends. Shadow checks through at least 5,000 eligible openings for the same-cohort comparison. `MATCH_CANDIDATES` defaults to 1,000. Charge live brief embeddings to the calling workspace under its run claim, and charge shadow brief embeddings to the shadow budget in step 5. Keep both separate from the crawl's posting-embedding cap.
2. **Every run, only new candidates go on.** Every match runs over the whole open index, so the first run and later runs share one path and a brief change needs no special case. Only candidates the workspace has not screened at their current version go on to step 3. In `live` mode that is a candidate with an assessment of its current version. In `shadow` mode no assessment is written, so the dry run records each screened candidate and version per workspace in `index_matches` and counts that record as screened. A candidate counts as screened only while its screening inputs are unchanged: it uses the same assessment version rules `store.py` already applies in live mode (policy, settings, and profile digests), and the shadow record carries the same digests, so a profile or settings edit makes every affected candidate due again in both modes. A repeat run therefore pays only for openings that entered the set or whose inputs changed since the last run. Do not add a saved score floor or a delta-only ranking. The [matching design](matching-design.md#stages-and-their-contracts) explains why.
3. **Into the workspace.** Candidates enter through `ingest_posting` with the opening's current version and identity keys, so a candidate already in the workspace from a watched board is reused, not duplicated.
4. **Title triage on index traffic.** `INDEX_TITLE_TRIAGE`, default on, sends candidates through the same batching, batch cap, and failure handling as `board_title_filter`, by calling the function that owns them. Their decisions are cached per workspace in one record for index candidates, keyed by the context digest a board uses. Factor the shared part out of `board_title_filter` if needed, without changing its behavior for boards. The shadow measures whether to keep it.
5. **Shadow mode.** Behind `INDEX_MATCH_MODE` with values `off`, `shadow`, and `live`, default `off`. In `shadow`, a full search runs discovery as today and the match step, triages and screens the match candidates in a dry run that writes nothing to the inbox. The dry run calls screening through its one entry point, so it uses whatever route `main` has: the funnel once AI block 7 has merged. Each record names that route, and the screening-dependent figures below count only records made on the funnel. It records per run: openings found by each path, by both, and by only one, split for discovery-only into ranked out, dropped by `check`, and not in the index, plus pool size, candidates, title triage drops, screened-visible openings, cost, and latency per stage. The dry run is capped per workspace per day by a named constant. Its paid calls bind the index workspace, not the person's, so they never use the person's lifetime provider budget or daily call allowance and live screening continues to own its assessment results. The index workspace has a $15 total dry-run budget and stops automatically when the next call will not fit. Its research shares the provider-wide Exa allowance.
6. **Bench.** Fill the later stage boundaries in idx-3a's `index_match` report from the shadow records: recall after `check` and after the cut, title triage losses, and the share of candidates screening leaves visible. Positives now include openings discovery found in shadow that screening left visible and no person dismissed, from every workspace.

## Leave alone

- The screening funnel and title triage prompts and schemas. This prompt calls them only.
- `check`, `board_facts`, and the saved facts. A wrong exclusion that traces to a rule or a fact is reported, not fixed here.
- Discovery, which keeps running in every mode, and watched-board refresh in `source_run`.

## Done when

- A database test shows an opening `check` excludes on saved facts is skipped and one with an unread fact is kept.
- A test shows the step still returns `MATCH_CANDIDATES` openings when `check` drops a whole page, and that a second match over an unchanged index sends no candidate to screening, in `live` and in `shadow` mode.
- A test shows an edit to the profile or settings makes an unchanged candidate set screen again in both modes, and an unrelated edit does not.
- A test shows an opening whose board facts alone would exclude it on mode or hiring area stays when its description facts are unread, including a remote opening tagged US-only for a workspace in Brazil.
- A test shows index candidates are split by the title batch cap and that a failed batch passes its titles through.
- A test shows live query embeddings charge the calling workspace and a shadow dry run charges its own budget, including the query embeddings. Neither draws from the crawl's posting-embedding cap.
- A database test shows a candidate already in the workspace is reused with its decisions preserved.
- A database test shows `shadow` mode leaves the inbox and `run_postings` exactly as `off` does.
- The unit, database, and browser suites pass.

## Impact evidence

From the shadow records, once the positive set holds at least 200 openings from at least 5 workspaces: recall at each stage boundary with its interval, every positive `check` dropped, title triage losses and savings, screened-visible openings per run from each path, cost per first run and per repeat run, and p95 match latency. Each figure is judged against its gate in the matching design. Set `INDEX_TITLE_TRIAGE` by its gate in this pull request or in a follow-up with this prefix.

Compare cuts of 1,000, 2,000, and 5,000 candidates after the fact checks on the same shadow cohort. Report which positives each cut misses, recall at the screening handoff, and first-run and repeat-run screening cost and p95 latency. Use that comparison to justify the proposed candidate budget before cutover.

## Owner actions

**Before merge**

- Give the agent OpenAI and AI Gateway evaluation keys.

**After merge**

- None.

**At deploy**

- Run the migration.
- Set `INDEX_MATCH_MODE=shadow` on the worker. The rollback is `off`.

## Stop and report if

- `check` drops a positive on a fact that is wrong. Name the opening, the fact, and its source. A positive dropped by a correct fact under the person's current settings is reported, not a stop.
- After 60 shadow full searches the positive set is still under 200. Report its size and which workspaces contribute.
- p95 match latency on a restored database exceeds `MATCH_P95_SECONDS`, default 10. Propose the SQL prefilter from the matching design.
