# idx-7 cadence and index budgets

On December 9, Pedro approved merging idx-7 with provisional settings. The study scripts below left the repository once
the settings held. Run them from commit bbaf4c69.

## Settings

| Decision | Setting | Follow-up |
| --- | --- | --- |
| Scheduled crawls | 05:00 and 17:00 UTC | Use the hourly sample to revisit cadence by source kind. Forem stopped after HTTP 429. The current Workday adapter meets managed challenges, so its cadence needs evidence from [the Workday file and gap-reader measurements](idx-4g.md). |
| Source discovery | $1.50/day | Use the completed budget curve and the yield from added sources to revisit this cap. |
| Description facts | $15/day | Revisit the ongoing cap with settled Responses Batch usage and two weekday crawl days across both scopes. |
| Temporary facts backlog cap | $60/day on the production worker | Restore `INDEX_FACTS_DAILY_USD=15` after the one-time backlog clears. |

The hourly sample and budget measurements continue after merge.

## Initial production observations

At 14:55 São Paulo time on December 9, the open index held **557,880 distinct
title and description inputs**. It had zero saved reads on the active Responses
step. Of those inputs, **12,906** had older location facts and **544,974** had
neither step's facts. A legacy Chat Completions batch of 11,121 requests was
still in flight with a **$13.0267** reservation.

The idx-4d projection of **$0.00009032/read** prices this snapshot at about
**$50.39**, including **$1.17** of step-change rereads already identifiable from
the cache. At $15/day, that is **3.36 days of spend** at full budget utilization
and with no new demand. This is a dollar-based floor. Expected drain time
requires settled Batch throughput, reservation turnover and daily arrivals.
[Idx-4d benchmark](idx-4d.md#deployment-and-reservations)

The completed Workday run for the 05:00 UTC slot attempted four sources, read
three in full and left **5,611** queued. The historical replay attributes
**30** newly uncached inputs to this initial load. The boards run for that slot had
attempted 15,351 sources when checked at 14:54 São Paulo time. It was still
running. Treat the daily need as unmeasured until the weekday sample closes.
[Workday challenge evidence](idx-4g.md#2-what-the-429s-are)

The first production discovery cohort had **932 sources registered** by 14:57
São Paulo time on December 9. First reads reached 877 and recorded 41,478 new
openings. Second reads reached 497 and recorded another 531 new openings.
Among those 497, the median second read saw 70 openings. The ledger recorded
**$0.7120** in discovery spend, or **$0.000017 per opening recorded** across
those two reads. This is the average for a partial launch-day cohort, including
sources resolved for free. It measures neither the marginal price of added
budget nor the steady daily yield. PR #368's cloud smoke added 35 sources in
seven searches for $0.50 and left its budget curve pending. [Idx-4a PR](https://github.com/pedroheyerdahl/rolewatch/pull/368)

## Reproduce the measurements

Run the tools from the checkout root with the server environment. Keep the
roster, per-source observations, provider output and benchmark snapshots under
ignored `data/`. Publish aggregate results. Keep both evaluation tools for later cadence and spend retuning.

### Cadence

Freeze the active registry before sampling. This draw uses the first eight
sources per kind ordered by a seeded hash of their IDs, or every source for a
kind with fewer than eight. The December 9 draw named 142 sources across 23
kinds. Eight sampled Workday endpoints are recorded as blocked without making
requests to them. The pilot captured 27 complete source observations on
455 HTTP requests. Forem returned HTTP 429, so the roster records it as
blocked. JobTech returned a transport error on the pilot read. The local
sampler runs with idle sleep inhibited. Its window starts at 16:00 São Paulo
time on December 9 and ends at 16:00 on December 12.

```sh
mkdir -p data/idx-7
ops/prod-sql.sh --csv > data/idx-7/roster.csv <<'SQL'
WITH roster AS (
    SELECT id,kind,employer AS name,url,count(*) OVER (PARTITION BY kind) AS population,
           row_number() OVER (PARTITION BY kind ORDER BY md5(id::text || ':idx-7-2026-12-09')) AS draw
    FROM rolewatch_index.sources WHERE state='active'
)
SELECT id,kind,name,url,population,
       CASE WHEN substring(url FROM '^https://([^/?#:]+)')='www.odwb.be'
            THEN 'Pilot HTTP 429' END AS blocked_reason
FROM roster WHERE draw<=8 ORDER BY draw,kind
SQL
server/.venv/bin/python -m rolewatch.evals.index_cadence sample data/idx-7/roster.csv data/idx-7/hourly.jsonl
server/.venv/bin/python -m rolewatch.evals.index_cadence report data/idx-7/hourly.jsonl
```

The sampler reads separately from production with the existing adapters.
It serializes requests per host, leaves a second between requests and stops
requests to a host after a 429, managed challenge or 503. The roster query
persists the pilot's Forem stop on `www.odwb.be`. Before a restart, edit the
existing `roster.csv` in place to preserve the draw. Copy `HTTP 429`,
`Managed challenge` and `HTTP 503` stops from earlier observations to the
matching rows' `blocked_reason`. Block any other rows that can reach the same
host, including sources that did not finish a read before the restart.

Resume into `data/idx-7/restarted.jsonl`. Set `--hours` to the original end
hour minus the restart's first observation hour (the next UTC hour). Both
endpoints are sampled. If only the final observation remains, use `--hours 1`
and trim the extra hour before reporting. Check that the report spans the
original 72 hours so the replay covers the two held-out days.

```sh
jq -c --arg end '2026-12-12T19:00:00+00:00' 'select(.hour <= $end)' \
  data/idx-7/hourly.jsonl data/idx-7/restarted.jsonl > data/idx-7/combined.jsonl
server/.venv/bin/python -m rolewatch.evals.index_cadence report data/idx-7/combined.jsonl
```

The first day warms detail lookups and estimates each source's hourly chance of
a job opening or closing. The report separately shows the hourly share of reads with
a membership or title and description change. It flags reads that deferred
detail pages and counts missing source-hours. A gap skips any slot at that
hour and censors openings whose fate crossed it. The remaining days replay 1, 2, 4 and 6 daily
slots anchored at 05:00 UTC, and compare the change-rate schedule at the same
expected request count. The latter blends the two schedules bracketing the
observed request budget without using misses to choose the blend.

An opening already present at the start can contribute a closure but no
opening event. A newly observed opening that closes before the next sampled
slot counts as a miss. An opening still present after the last slot is
right-censored. Delay starts at the first hourly detection. Openings that
come and go within one hour are outside this measurement. Compare the two
held-out days and extend kinds with too few events before drawing conclusions.
The reported seconds are the sum of sample read times, including pacing.
Use production crawl steps for write time and whole-run throughput. For
detail boards, estimate listing cost from the lowest hourly cost in training
and carry the remaining work forward to the next slot. This charges for
some short-lived pages that the slower crawl would never fetch. For the
change feed, charge for elapsed windows and one overlap per read.

### Daily facts demand and backlog

```sh
server/.venv/bin/python -m rolewatch.evals.index_budget_evidence sample 2026-12-10 2026-12-12
server/.venv/bin/python -m rolewatch.evals.index_budget_evidence demand 2026-12-10 2026-12-12
server/.venv/bin/python -m rolewatch.evals.index_budget_evidence backlog --previous-step \
  7d5d0889e3cb317b91158d8ff61a78987d3faf25a926187b7be796206794c038
server/.venv/bin/python -m rolewatch.evals.index_budget_evidence batch BATCH_ID
```

Dates are UTC and the end is exclusive. Use the crawl sample to check that the
two days have both runs per scope and to disclose partial coverage. The demand
query attributes retained posting versions to completed scheduled crawls,
including Workday, using the run timestamps and the sources the run read.
It excludes a source's scheduled window when a manual crawl of that source
overlaps it. Use `manual_overlap_sources` in the crawl sample to report how
many source windows each slot and scope lost to that overlap. Partial-feed
writes remain eligible in windows without a manual overlap.
It hashes the exact title and description using the index's
cache expression and counts each new uncached input once across sources and
days. Attribute the work to its scheduled slot's UTC day, including writes
after midnight. Separate first reads by discovery cohort day from reads on
sources with a prior complete read. Show sources that have never completed
as separate cohorts, including a separate row for the unfinished JobTech
feed. Count older keys due again and first reads of bulk additions in the
backlog. Keep lost, superseded and not-yet-attempted coverage in view. The
database has version history and saved facts, with no historical snapshot of
exactly which version was current at every worker scan.

The December 8 production replay finds **4,630** recurring uncached inputs
after the attribution fix, down from the original query's **31,941**. It
assigns **30,962** distinct new inputs to the incomplete JobTech feed and
**26,755** to other sources without a complete read. These slots predate
the measurement window for the budget decision.

Use Responses batch IDs observed on the production worker at the active digest.
Use the worker's `index_location_batch_finished` event for settled spend,
paid reads, cache hits, and the number of requests priced at their hold. For
batches from before those fields shipped, the batch command summarizes
provider output through the worker's usage parser. It reports missing and
unpriced usage and only gives a mean when all costs are accounted for.
Use the ledger's holds and timestamps to measure reservation turnover.

### Discovery

```sh
server/.venv/bin/python -m rolewatch.evals.index_budget_evidence discovery 2026-12-09 2026-12-12
```

Use idx-4a's frozen registry and benchmark references for the live
`source_discovery` eval. Compare **$0.75, $1.50 and $3.00**, each with its own
disposable database and the same snapshot, under one **$10** evaluation cap.
Report paid spend, sources, openings and bench misses gained per arm, with
incremental spend divided by incremental openings between adjacent arms.
Follow production cohorts through their second reads to check whether the
first-read yield persists. The earlier idx-4a local report had no completed
arms after a crawl timeout and an Exa HTTP 402. The December 9 rerun reached
live Exa and is in progress.
