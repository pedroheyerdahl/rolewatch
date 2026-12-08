# idx-6. Cadence and spend review

| | |
|---|---|
| Pull request title | Starts with `idx-6 - ` |
| Batch | idx-6, alone. Wave G, after idx-5. |
| Starts after | idx-5 is merged and the index has run live for two weeks |
| Class | Tooling, plus constant changes the owner approves |
| Paid runs | Extra crawls and bench runs, capped at \$10 |
| Needs the owner | Decide the cadence and the discovery budget |

## Goal

Decide from measurement whether to crawl more or less often than twice a day, and whether to raise or cut the source discovery budget. Then retire this folder.

## Read first

- The idx-2b scorecards since cutover, idx-4a's `source_discovery` scorecards, and the index workspace's ledger.
- `CRAWL_SLOTS` from idx-1 and `SOURCE_DISCOVERY_DAILY_USD` from idx-4a.

## Build

1. **Cadence sample.** For a random named share of sources per kind, crawl hourly for one week alongside the normal slots. Report, per kind, how many openings opened and closed between slots, the hours by which twice-daily crawls missed them, and what crawling at 1, 2, 4, and 6 slots a day would cost in requests and worker time.
2. **Discovery budget.** From idx-4a's scorecards and the cost of each added source's openings over time, report the marginal cost per added opening at the current budget, and where it starts to rise.
3. **Recommendation.** A table per source kind with the recommended slots and the expected change in misses and spend, plus a recommended discovery budget. Change the constants in this pull request only as the owner decides.
4. **Retire the folder.** Delete `docs/job-index-rollout/`. Remove every link to it, including the sentence in the opening paragraph of AI workflows and the links from the AI workflow rollout if that folder still exists. Move any measurement a standing decision cites into [AI workflows](../AI_WORKFLOWS.md) or [the architecture](../ARCHITECTURE.md) as one sentence with its sample size.

## Leave alone

- Everything except crawl slot constants and the discovery budget.

## Done when

- The recommendation table is in the pull request with its measurements.
- `rg -n "job-index-rollout" .` returns nothing outside Git history.

## Impact evidence

The cadence sample results by kind, the budget curve, and the recommendation.

## Owner actions

**Before merge**

- Decide the crawl cadence per source kind and the discovery budget.

**After merge**

- None.

**At deploy**

- Set `SOURCE_DISCOVERY_DAILY_USD` on the worker to the decided figure. The rollback is the previous slots and budget.

## Stop and report if

- The hourly sample cannot run without throttling the sources it samples.
