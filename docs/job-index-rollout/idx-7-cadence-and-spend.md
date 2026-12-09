# idx-7. Cadence and index budgets

| | |
|---|---|
| Pull request title | Starts with `idx-7 - ` |
| Batch | idx-7, alone. |
| Starts after | idx-4d is merged (it is). Build starts now; the facts budget waits only for the evidence step 3 names. |
| Class | Tooling, plus constant changes the owner approves |
| Paid runs | Extra crawls and bench runs, capped at \$10 |
| Needs the owner | Decide the cadence and the two index budgets |

## Goal

Decide from measurement, within days, how often to read each source and whether to raise or cut the two budgets the index runs on: source discovery and description facts. The screening budget per first run, the deferred matching items, and retiring this folder need live index matching, so they moved to [idx-8](idx-8-matching-review.md).

## Read first

- The idx-2b scorecards, idx-4a's `source_discovery` scorecards, the `crawl_runs` summaries, and the index workspace's ledger.
- `CRAWL_SLOTS` from idx-1, `SOURCE_DISCOVERY_DAILY_USD` from idx-4a, and `INDEX_FACTS_DAILY_USD` from idx-4c.
- [idx-4d's results](results/idx-4d.md).

## Build

1. **Cadence sample.** For a random named share of sources per kind, read each source hourly alongside the normal slots for at least three days, longer for any kind whose figures have not settled. Report, per kind, how many openings opened and closed between slots, the hours by which twice-daily crawls missed them, and what crawling at 1, 2, 4, and 6 slots a day would cost in requests and worker time. Also estimate each sampled source's own change rate from the share of reads that found a change, and report whether scheduling sources by their change rate beats a schedule per kind at the same request count. [Cho and Garcia-Molina](https://dl.acm.org/doi/10.1145/857166.857170)
2. **Discovery budget.** From idx-4a's scorecards and the cost of each added source's openings over time, report the marginal cost per added opening at the current budget, and where it starts to rise.
3. **Facts budget.** Measure two things, not a week of crawls:
   - **Cost per read** from the settled usage of idx-4d's production batches, thousands of reads with real cache hits, not the benchmark estimate.
<<<<<<< HEAD
   - **Daily need** from the reads the worker actually pays for: distinct uncached reads per day, keyed the way the worker's saved-facts lookup keys them, so a new posting version whose title and description are unchanged costs nothing. Count every crawl scope, Workday included, over at least two days of completed crawls after idx-4d deployed. Report two parts and budget for both: recurring reads on sources an earlier crawl already read, and recurring first reads of sources that discovery adds each day at the current discovery budget. Weekdays are the busiest, so they bound the need from above. Re-reads a deploy causes, such as a step digest change or a new version rule, and one-time imports such as a bulk source harvest go to the backlog estimate, not the daily need.
=======
   - **Daily need** from new and changed posting versions per completed crawl, counted only on sources an earlier crawl already read, so the first-read backlog and newly discovered sources don't inflate it. Use at least two completed full crawls after idx-4d deployed. Weekday crawls are the busiest, so they bound the need from above.
>>>>>>> origin/main
   Report the unread backlog and the days the recommended budget takes to drain it separately from the steady-state need. Days spent draining the backlog don't show the steady-state budget is too small.
4. **Recommendation.** A table per source kind with the recommended slots and the expected change in misses and spend, and the two recommended budgets. Change the constants in this pull request only as the owner decides.

## Leave alone

- Everything except crawl slot constants and the two budgets. `MATCH_CANDIDATES` and the deferred matching items belong to idx-8.

## Done when

- The recommendation table is in the pull request with its measurements.

## Impact evidence

The cadence sample results by kind and how stable they are, the discovery budget curve, cost per read and steady-state daily need with their samples, backlog drain time, and the recommendation.

## Owner actions

**Before merge**

- Decide the crawl cadence per source kind and the two budgets.

**After merge**

- None.

**At deploy**

- Set `SOURCE_DISCOVERY_DAILY_USD` and `INDEX_FACTS_DAILY_USD` on the worker to the decided figures. The rollback is the previous slots and budgets.

## Stop and report if

- The hourly sample cannot run without throttling the sources it samples.
- A source kind has too few opens and closes in the sample to judge its cadence.
