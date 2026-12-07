# idx-2a. Registry harvest

| | |
|---|---|
| Pull request title | Starts with `idx-2a - ` |
| Batch | idx-2, prompted with idx-2b to idx-2d. Wave B, alongside AI workflow rollout 5. |
| Starts after | idx-1 is merged |
| Class | Neutral for users. It adds sources to the registry. |
| Paid runs | None. The Common Crawl index is free to query. |
| Needs the owner | Merge |

## Goal

Find every public ATS board the web index has seen and add the live ones to the registry. An open-source harvester reports about 95,000 company identifiers from Common Crawl URL indexes across 20 ATS host patterns, against a few hundred boards Rolewatch knows today.

## Read first

- `PUBLIC_FEEDS` in `server/rolewatch/boards/feeds.py`, `ADAPTERS`, `validate_source`, and `ats_lead` in `server/rolewatch/boards/__init__.py`. Every adapter's `route` and `search_domains` names the hosts to harvest.
- `index_store.py` from idx-1.
- Common Crawl's [index server and columnar URL index](https://commoncrawl.org/blog/june-2026-crawl-archive-now-available). One crawl is published each month.

## Build

1. **Host patterns from the adapters.** Derive the host and path patterns from `ADAPTERS` and `PUBLIC_FEEDS` so a new adapter is harvested with no edit to the harvester. A pattern that cannot be derived is a constant in the adapter's module, not in the harvester.
2. **Harvester.** `server/rolewatch/index_harvest.py` with a `python -m rolewatch.index_harvest --crawl CC-MAIN-YYYY-WW` entry point. Query the Common Crawl CDX index per host pattern, page through results, run each URL through `ats_lead` to get a board and requisition, and keep distinct boards. Respect the index server's rate limit with a named delay.
3. **Validation.** Read each candidate board once through `collect` with a named concurrency cap. A board that returns a valid listing is registered with origin `harvest`. A 404 or invalid response is recorded as rejected with the reason, so the next harvest skips it until a later crawl sees it again.
4. **Monthly run.** The worker runs the harvest for the newest crawl once per crawl. Record the crawl ID on the harvest so it never runs twice for one crawl.
5. **Report.** The command prints candidates per ATS kind, boards validated, boards rejected by reason, and boards new to the registry.

## Leave alone

- Adapters, apart from exposing host patterns.
- Workspace tables, screening, and discovery.

## Done when

- A unit test with a stubbed CDX reply and stubbed board reads shows candidates per kind, validation, rejection, and that a rejected board is skipped on the next harvest of the same crawl.
- A unit test shows a new entry in `ADAPTERS` is harvested with no edit to the harvester.
- The unit and database suites pass.

## Impact evidence

One real harvest against the newest crawl on a local database: candidates, validated boards, and openings the next crawl added, per ATS kind. Crawl duration before and after the new boards.

## Owner actions

**Before merge**

- None.

**After merge**

- None.

**At deploy**

- Run the harvest once by hand for the newest crawl and watch the following crawl's duration on the admin page. If the crawl no longer fits between slots, raise the crawl concurrency constant from idx-1 or pause harvested sources by kind. The rollback is retiring sources with origin `harvest`.

## Stop and report if

- The Common Crawl index server refuses the query rate needed to finish one harvest in a day.
