# idx-4e. Workday coverage

| | |
|---|---|
| Pull request title | Starts with `idx-4e - ` |
| Batch | idx-4. Runs beside idx-4d and idx-4f. |
| Starts after | idx-2d and the Workday proxy lanes are merged (they are). |
| Class | Neutral for users |
| Paid runs | None beyond the existing proxy plan |
| Needs the owner | Merge |

## Outcome

Merged as PR 396 on 2026-12-09. The rolling, paced crawl did not raise recall: Workday's 429s are Cloudflare challenges that come at any pace. [idx-4g](idx-4g-workday-daily-dataset.md) takes over the coverage goal, and keeps this crawl only for what its dataset lacks.

## Goal

Hold at least 95% of the Workday openings per-user search finds, so Workday passes the [coverage gate](README.md#coverage-gate) on its own. On December 9 the index held 1.8% of them, which alone blocks [idx-6](idx-6-cutover.md).

## Read first

- [idx-2d](idx-2d-enterprise-sites.md), `server/rolewatch/boards/workday.py`, the proxy lanes in the index crawl, and the latest `user_finds` scorecard. [idx-2b results](results/idx-2b.md)

## Build

1. **Forensics.** On the latest scorecard, take each missed Workday find and record whether its tenant is registered, when the tenant was last read completely, and why each read failed or stopped. Group the misses by cause.
2. **Crawl.** If rate limits remain the main cause, replace the twice-daily Workday pass with a continuous incremental crawl: a rolling queue that reads every tenant at least every 12 hours, paces requests per proxy IP, and resumes where it stopped after a deploy. Detail reads stay limited to new requisitions plus a named share of known ones. If registration is the main cause, register the missing tenants through the existing registry path.
3. **Measure** recall on two consecutive scorecards after the change.

## Leave alone

- Other source kinds, and Workday boards that users add.

## Owner actions

**At deploy**

- None beyond the migration, if one is added. Without a migration, the rollback is the previous Workday slot. With one, the rollback is a forward fix that keeps it, because the previous release refuses a newer schema at startup.

## Stop and report if

- The 10 proxy IPs cannot read every tenant within 12 hours at a pace Workday accepts. Report the throughput and what more egress would cost. Do not buy more without the owner.
