# idx-8. Screening budget and matching review

| | |
|---|---|
| Pull request title | Starts with `idx-8 - ` |
| Batch | idx-8, alone. |
| Starts after | idx-6 is merged and the index has served at least 28 live crawls |
| Class | Tooling, plus constant changes the owner approves |
| Paid runs | Bench runs, capped at \$10 |
| Needs the owner | Decide the screening budget and which deferred items to start |

## Goal

Decide from live index matching how many candidates each first run screens, report whether each deferred matching item has met its condition, including learned ranking, and retire this folder. idx-7 settled the crawl cadence and the index budgets.

## Read first

- idx-5's `index_match` scorecards on live runs, the idx-2b scorecards since cutover, and the index workspace's ledger.
- `MATCH_CANDIDATES` from idx-5.
- [Matching design](matching-design.md), its deferred items in particular, and idx-7's pull request.

## Build

1. **Screening budget.** From live `index_match` scorecards, recall and cost per first run at `MATCH_CANDIDATES` of 600, 1,000, and 2,000.
2. **Deferred items.** For each deferred item in the matching design, report whether its condition is met, with the figure. For learned ranking, count labeled applies and dismissals by workspace.
3. **Recommendation.** The recommended `MATCH_CANDIDATES` with its expected recall and cost, and each deferred item to start. Change the constant in this pull request only as the owner decides.
4. **Retire the folder.** Delete `docs/job-index-rollout/`. Remove every link to it, including the sentence in the opening paragraph of AI workflows and the links from the AI workflow rollout if that folder still exists. Move any measurement a standing decision cites into [AI workflows](../AI_WORKFLOWS.md) or [the architecture](../ARCHITECTURE.md) as one sentence with its sample size.

## Leave alone

- Everything except `MATCH_CANDIDATES`. A deferred item the owner starts becomes its own pull request.

## Done when

- The recommendation is in the pull request with its measurements.
- `rg -n "job-index-rollout" .` returns nothing outside Git history.

## Impact evidence

Recall and cost per first run at each candidate count, the deferred-item conditions, and the recommendation.

## Owner actions

**Before merge**

- Decide `MATCH_CANDIDATES` and which deferred items to start.

**After merge**

- None.

**At deploy**

- None beyond the merged constant. The rollback is the previous `MATCH_CANDIDATES`.
