# idx-2d. Enterprise career sites

| | |
|---|---|
| Pull request title | Starts with `idx-2d - ` |
| Batch | idx-2, prompted with idx-2a to idx-2c. Wave B, alongside AI workflow rollout 5. |
| Starts after | idx-1 is merged |
| Class | Neutral for users. New sources feed only the index. |
| Paid runs | None |
| Needs the owner | Fixed outbound IP or proxy for the crawl, merge |

## Goal

Cover large employers. Most of them run Workday, Oracle (Recruiting Cloud and Taleo), or SAP SuccessFactors, with iCIMS common in the mid-market. Rolewatch reads Workday boards that users add, but cannot find tenants on its own and has no adapter for the others.

## Read first

- `server/rolewatch/boards/workday.py`, including `request_context`, `WorkdayRateLimited`, `detail_targets`, and `confirmed_closures`. The cooldown and partial-read rules apply to every enterprise adapter.
- `collect_boards` in `server/rolewatch/collector.py`, which gives throttled Workday boards a second pass.
- idx-1's per-host concurrency constant and the crawl's closure rules.

## Build

0. **Egress check.** In December 2026, Workday answered production with HTTP 429 on the first request of 69 of 70 board checks, even after hours idle. From a residential IP the same requests worked. Before building adapters, read one Workday tenant and one site of each new kind from the production worker. If they are throttled, the owner turns on a fixed outbound IP (Railway Pro) or a proxy for enterprise hosts, and the probe runs again. Report results per kind.
1. **Workday tenant discovery.** From Workday hosts in the newest Common Crawl index, resolve each tenant's data center and career sites. Read site names from the tenant's robots.txt, which lists one sitemap per career site. Register each site as a `workday` source. Probing is limited to the hosts the index has seen.
2. **iCIMS, SuccessFactors, Oracle Recruiting Cloud, and Taleo adapters.** Each reads the public career-site listing and job detail the site serves to anonymous visitors, prefers structured `JobPosting` data where the detail page has it, and maps facts into `source_facts`. Each registers its host patterns so idx-2a harvests it.
3. **Throttling.** Every enterprise kind uses a per-tenant cooldown like Workday's and defers throttled sources to a second pass in the same crawl.
4. **Detail reads only for new requisitions.** On a crawl, fetch details only for requisitions not already in the index, plus a named share of known ones per crawl to catch edits. idx-1 registers Workday sources paused. Resume them once the egress check passes and this step lands.

## Leave alone

- Workday behavior for workspace boards in `source_run`.
- Screening and discovery.

## Done when

- Unit tests on saved public responses for each adapter, covering listing pages, a detail page, a closed requisition, and a throttled response.
- A unit test shows tenant discovery producing career sites from a saved robots.txt.
- A unit test shows only new requisitions get detail reads, plus the named share of known ones.
- The unit suite passes.

## Impact evidence

Tenants and career sites found per kind, openings one crawl adds per kind, detail requests per crawl, and throttled sources per crawl.

## Owner actions

**Before merge**

- Turn on the fixed outbound IP or proxy if the egress check shows throttling.

**After merge**

- None.

**At deploy**

- Watch throttled and paused sources on the admin page after the first crawl. The rollback is pausing sources by kind.

## Stop and report if

- The egress check still shows throttling after the fixed IP or proxy is on.
- A kind's anonymous career site needs a token that rotates per session and cannot be read without a browser.
