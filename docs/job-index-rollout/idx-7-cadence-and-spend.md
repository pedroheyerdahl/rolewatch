# idx-7. Cadence and spend review

| | |
|---|---|
| Pull request title | Starts with `idx-7 - ` |
| Batch | idx-7, alone. |
| Starts after | idx-4d has been deployed for at least 14 live crawls, and idx-6 is merged with the index having served at least 28 live crawls |
| Class | Tooling, plus constant changes the owner approves |
| Paid runs | Extra crawls and bench runs, capped at \$10 |
| Needs the owner | Decide the cadence and the three budgets |

## Goal

Decide from measurement how often to read each source, and whether to raise or cut the three budgets the index runs on: source discovery, description facts, and the screening budget per first run. Report whether learned ranking is ready to start. Then retire this folder.

## Read first

- The idx-2b scorecards since cutover, idx-4a's `source_discovery` scorecards, idx-5's `index_match` scorecards on live runs, and the index workspace's ledger.
- `CRAWL_SLOTS` from idx-1, `SOURCE_DISCOVERY_DAILY_USD` from idx-4a, `INDEX_FACTS_DAILY_USD` from idx-4c, and `MATCH_CANDIDATES` from idx-5.
- [Matching design](matching-design.md), its deferred items in particular.

## Build

1. **Cadence sample.** For a random named share of sources per kind, read each source hourly alongside the normal slots until each has at least 150 hourly reads. Report, per kind, how many openings opened and closed between slots, the hours by which twice-daily crawls missed them, and what crawling at 1, 2, 4, and 6 slots a day would cost in requests and worker time. Also estimate each sampled source's own change rate from the share of reads that found a change, and report whether scheduling sources by their change rate beats a schedule per kind at the same request count. [Cho and Garcia-Molina](https://dl.acm.org/doi/10.1145/857166.857170)
2. **Discovery budget.** From idx-4a's scorecards and the cost of each added source's openings over time, report the marginal cost per added opening at the current budget, and where it starts to rise.
3. **Facts and screening budgets.** From idx-4c's coverage reports over a representative period after idx-4d deployed, and idx-4d's cost per read, the share of days the facts budget ran out and the unread share it left. From live `index_match` scorecards, recall and cost per first run at `MATCH_CANDIDATES` of 600, 1,000, and 2,000.
4. **Deferred items.** For each deferred item in the matching design, report whether its condition is met, with the figure. For learned ranking, count labeled applies and dismissals by workspace.
5. **Recommendation.** A table per source kind with the recommended slots and the expected change in misses and spend, the three recommended budgets, and each deferred item to start. Change the constants in this pull request only as the owner decides.
6. **Retire the folder.** Delete `docs/job-index-rollout/`. Remove every link to it, including the sentence in the opening paragraph of AI workflows and the links from the AI workflow rollout if that folder still exists. Move any measurement a standing decision cites into [AI workflows](../AI_WORKFLOWS.md) or [the architecture](../ARCHITECTURE.md) as one sentence with its sample size.

## Leave alone

- Everything except crawl slot constants and the three budgets. A deferred item the owner starts becomes its own pull request.

## Done when

- The recommendation table is in the pull request with its measurements.
- `rg -n "job-index-rollout" .` returns nothing outside Git history.

## Impact evidence

The cadence sample results by kind, the discovery budget curve, the facts and screening budget figures, the deferred-item conditions, and the recommendation.

## Owner actions

**Before merge**

- Decide the crawl cadence per source kind, the three budgets, and which deferred items to start.

**After merge**

- None.

**At deploy**

- Set `SOURCE_DISCOVERY_DAILY_USD` and `INDEX_FACTS_DAILY_USD` on the worker to the decided figures. The rollback is the previous slots and budgets.

## Stop and report if

- The hourly sample cannot run without throttling the sources it samples.
