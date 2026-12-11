# idx-8. Screening budget and matching review

| | |
|---|---|
| Pull request title | Starts with `idx-8 - ` |
| Batch | idx-8, alone. |
| Starts after | idx-6 is merged and the paired benchmark's labeled sample holds at least 200 distinct positives from at least 5 workspaces |
| Class | Tooling, plus constant changes the owner approves |
| Paid runs | Bench runs, capped at \$10 |
| Needs the owner | Decide the screening budget and which deferred items to start |

## Goal

Decide from live index matching how many candidates each first run screens, report whether each deferred matching item has met its condition, including learned ranking, and retire this folder. idx-7 recorded the provisional crawl cadence and index budgets.

## Read first

- The [matching backtest and current screening cap](../OPERATIONS.md#index-matching), post-cutover `index_coverage` scorecards, and the index workspace’s spend ledger.
- The [shadow backtest](results/idx-5.md) and [cutover measurements](results/idx-6.md) for the pre-cutover baseline.
- The [deferred matching items and their conditions](matching-design.md#deferred-with-the-condition-that-brings-each-back) and the [cadence and budget measurements](results/idx-7.md) from [idx-7](https://github.com/pedroheyerdahl/rolewatch/pull/405).

## Build

1. **Screening budget.** Live runs screen at one configured cap and idx-6 removes shadow mode, so live scorecards can't compare caps. Run a paired benchmark instead: the caps 600, 1,000, and 2,000 against the same labeled sample of post-cutover first runs, the same index snapshot, and the same briefs. Users can only act on jobs the live cap surfaced, so decisions alone make any cap above it look free of gain. Add positives judged independently of the live run, by hand labels on a random sample of candidates ranked between the live cap and 2,000. Report, per cap, recall on strong positives and the screening spend of a first run, including title triage.
2. **Deferred items.** For each deferred item in the matching design, report whether its condition is met, with the figure. For learned ranking, count labeled applies and dismissals by workspace.
3. **Recommendation.** The recommended `MATCH_CANDIDATES` with its expected recall and cost, and each deferred item to start. Change the constant in this pull request only as the owner decides.
4. **Retire the folder.** Delete `docs/job-index-rollout/`. Remove every link to it, including the sentence in the opening paragraph of AI workflows and the links from the AI workflow rollout if that folder still exists. Move any measurement a standing decision cites into [AI workflows](../AI_WORKFLOWS.md) or [the architecture](../ARCHITECTURE.md) as one sentence with its sample size.

## Leave alone

- Everything except `MATCH_CANDIDATES`. A deferred item the owner starts becomes its own pull request.

## Done when

- The recommendation is in the pull request with its measurements.
- `rg -n "job-index-rollout" .` returns nothing outside Git history.

## Impact evidence

Recall and first-run screening spend at each cap from the paired benchmark, with its sample size, the deferred-item conditions, and the recommendation.

## Owner actions

**Before merge**

- Decide `MATCH_CANDIDATES` and which deferred items to start.

**After merge**

- None.

**At deploy**

- None beyond the merged constant. The rollback is the previous `MATCH_CANDIDATES`.

## Stop and report if

- The paired benchmark at all three caps would cost more than the paid cap. Report the cost and ask the owner.
