# idx-6. Cutover

| | |
|---|---|
| Pull request title | Starts with `idx-6 - ` |
| Batch | idx-6, alone. |
| Starts after | idx-5 is merged, its shadow records meet the evidence size in its impact evidence, and the [coverage gate](README.md#coverage-gate) holds |
| Class | Behavior-changing |
| Paid runs | Final shadow comparison and re-measurement on index traffic, capped at \$20 |
| Needs the owner | The gate decision |

## Goal

Make the index the only way runs find openings and remove per-user discovery, its settings, and its benchmarks in the same change.

## Read first

- [Matching design](matching-design.md), the shadow records and `index_match` scorecards from idx-5, and the `user_finds` scorecards from idx-2b.
- `server/rolewatch/discovery.py`, `discovery_leads.py`, `preferred.py`, `jobgether.py`, the Hacker News fetch, `DISCOVERY_MAX_*` in `config.py`, and the `discovery_run`, `discovery_planner`, and `preferred_selection` targets and recordings.
- [AGENTS.md](../../AGENTS.md) on replacing a path: callers updated, superseded code, settings, and tests removed together.

## Build

1. **Gate.** Cut over only when all of these hold. Otherwise stop and report.
   - Coverage: in each of the last four weekly coverage scorecards, on at least 500 openings per-user discovery verified, the index held at least 95% of them open around the time per-user search found them, as idx-4a scores it, in total and on every source kind with at least 50 of them. A week below the bar restarts the count. [Coverage gate](README.md#coverage-gate)
   - Matching: the end-to-end recall, no-wrong-drops, and cost gates in the matching design pass on idx-5's evidence.
   - Yield: shadow runs on the funnel found at least as many of the independently labeled positives in the inbox as discovery, at lower cost per run.
   - Total spend: provider spend over the same period at the observed run volume, with source discovery, description facts, and embeddings included, is at most today's discovery spend, or the owner decides to accept the difference.
2. **Re-measure the defaults on index traffic.** The screening funnel was tuned on board and discovery traffic. Index candidates arrive ranked and already checked, and many have their description facts saved, so far fewer end at an early stage. Before switching, build a fresh sample of index candidates with the screening sample builder, rerun the composed `screening` scorecard on it, report the share of candidates each funnel stage ends, and keep or switch each default by the impact gate. idx-5 already decided title triage on index traffic. Record the scorecard in the pull request.
3. **Switch.** `INDEX_MATCH_MODE` defaults to `live`. Full searches and scheduled runs run the match step and watched-board refresh. Remove the `shadow` and `off` modes.
   Include material board facts in the crawler's posting version and reconcile existing version references
   in a one-time database migration. Preserve posting history and reuse embeddings when their input text is unchanged.
4. **Remove.** Delete the per-user planner, its prompts, Exa search budget, Jobgether and Hacker News lead paths (their sources move into the registry if idx-4a has not already added them), preferred-employer selection, `DISCOVERY_MAX_*`, the writes to `discovery_leads`, the related eval targets and recordings, and their tests. A preferred company becomes a registry source: adding one in Settings registers its careers source.
5. **Docs.** Rewrite discovery in [the architecture](../ARCHITECTURE.md) and [AI workflows](../AI_WORKFLOWS.md) sections 3 and 5 to describe the index, the crawl, the source discovery agent, and the match cascade. Move the parts of the [matching design](matching-design.md) that stay true into those sections, and any measurement a standing decision cites.

## Leave alone

- Watched boards, which users still add and which the crawl reads.
- Screening.

## Done when

- `rg -n "run_search_agent|DISCOVERY_MAX" server web` returns nothing, and no code path writes `discovery_leads`.
- A full search on a restored database completes through the match step only.
- The unit, database, and browser suites pass.

## Impact evidence

The gate figures, the final shadow comparison, the screening scorecard on index traffic with the default each stage keeps, and the change in provider spend per run and in total over the period.

## Owner actions

**Before merge**

- Record the gain and p95 ceiling for any default the re-measurement might switch, before the candidate runs.
- Give the agent OpenAI and AI Gateway evaluation keys.
- Decide from the gate figures and the re-measured defaults.

**After merge**

- None.

**At deploy**

- Remove the environment variables the pull request lists as no longer read.
- The rollback is redeploying the previous release. For that reason `discovery_leads` is dropped by a separate migration in the next pull request with this prefix, once the owner confirms the rollback is no longer needed. Export the table first if its history is wanted.

## Stop and report if

- Any gate in build step 1 fails. Name the gate and its figure.
