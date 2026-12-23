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

- The [matching backtest and current screening cap](../OPERATIONS.md#index-matching),
  post-cutover `index_coverage` scorecards, and the index workspace’s spend ledger.
  Use the offline backtest to cross-check recall at 1,000 and 2,000 on the
  post-cutover cohort. Its recall denominator includes only positives with
  ranking evidence. Use the paired benchmark below for the rollout decision.
- The [shadow backtest](results/idx-5.md) and [cutover measurements](results/idx-6.md) for the pre-cutover baseline.
- The [deferred matching items and their conditions](matching-design.md#deferred-with-the-condition-that-brings-each-back) and the [cadence and budget measurements](results/idx-7.md) from [idx-7](https://github.com/pedroheyerdahl/rolewatch/pull/405).

## Build

1. **Screening budget.** Run a paired benchmark at caps of 600, 1,000, and 2,000 using the same post-cutover first runs, index snapshot, and briefs. Draw independent hand labels at random from each eligible rank band (1–600, 601–1,000, and 1,001–2,000), regardless of which openings the live run surfaced. Use the same labels at all three caps. Record each band's eligible population and sample size. Multiply its sampled positive rate by its population to estimate the number of positives in the band. For each cap, report the estimated share of positives in the top 2,000 retained at that cap. Report recall against all known workspace positives separately, including how many fall beyond rank 2,000 or never enter the ranking. State both denominators and the limits of each label source. Report first-run screening spend, including title triage, for each cap.
2. **Deferred items.** For each deferred item in the matching design, report whether its condition is met, with the figure. For learned ranking, count labeled applies and dismissals by workspace.
3. **Recommendation.** The recommended `MATCH_CANDIDATES` with recall on known positives, the estimated share retained within the top 2,000, first-run cost, and each deferred item to start. If the owner chooses a new cap, update the default and its deployment defaults and documentation together.
4. **Retire the folder.** Record the owner’s decisions and any conditions that still govern deferred work in [AI workflows](../AI_WORKFLOWS.md) or [the architecture](../ARCHITECTURE.md). Move any measurement a standing decision cites with its sample size. Move any benchmark procedure still in use into [Development](../DEVELOPMENT.md). Delete this folder and remove every link to it, including the sentence in the opening paragraph of AI workflows.

## Leave alone

- Runtime behavior outside the screening cap. A deferred item the owner starts becomes its own pull request.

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
