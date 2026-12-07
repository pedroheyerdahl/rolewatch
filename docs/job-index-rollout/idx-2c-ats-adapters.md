# idx-2c. More ATS adapters

| | |
|---|---|
| Pull request title | Starts with `idx-2c - ` |
| Batch | idx-2, prompted with idx-2a, idx-2b, and idx-2d. Wave B, alongside AI workflow rollout 5. |
| Starts after | idx-1 is merged |
| Class | Neutral for users. New sources feed only the index. |
| Paid runs | None |
| Needs the owner | Merge |

## Goal

Read the public board feeds of ATS products Rolewatch does not support yet, so the harvest in idx-2a can register their boards. Start with Recruitee, Personio, BambooHR, JazzHR, Rippling, and Pinpoint, then any other ATS whose public feed lists at least 1,000 boards in the newest Common Crawl index.

## Read first

- `server/rolewatch/boards/feeds.py`, `smartrecruiters.py`, `breezy.py`, and the `Adapter` type in `server/rolewatch/boards/common.py`. A new adapter follows the closest existing one.
- `structured_source_facts` and `posting_location` in `server/rolewatch/boards/__init__.py`. Structured facts are emitted by the adapter, never inferred in screening. [The standard posting](../AI_WORKFLOWS.md#32-the-standard-posting)
- The tests for existing adapters under `server/tests/unit/`.

## Build

1. One adapter per ATS, registered in `ADAPTERS`, with its host patterns, `posting_key`, location, workplace, employment, and pay mapping into `source_facts`, and a description.
2. Each adapter reads only the public, unauthenticated feed the ATS publishes for career sites. An ATS without one is listed in the pull request and skipped.
3. Count boards per ATS in the newest Common Crawl index with idx-2a's host patterns, or with a CDX query when idx-2a has not merged, and add any other ATS above 1,000 boards in the same way.

## Leave alone

- Existing adapters, screening, and `source_run`.

## Done when

- Each adapter has unit tests on a saved public payload, including a closed posting, a remote posting with applicant locations, and published pay when the ATS exposes it.
- Each adapter's hosts are matched by `ats_lead` and validated by `validate_source`.
- The unit suite passes.

## Impact evidence

For each adapter, the boards found in the newest crawl, the boards that validate, and the openings one crawl adds.

## Owner actions

**Before merge**

- None.

**After merge**

- None.

**At deploy**

- None. Harvested boards for the new kinds appear after the next harvest.

## Stop and report if

- An ATS's public feed needs a key or a login.
