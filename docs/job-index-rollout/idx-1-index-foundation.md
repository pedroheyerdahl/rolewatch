# idx-1. Index foundation

| | |
|---|---|
| Pull request title | Starts with `idx-1 - ` |
| Batch | idx-1, alone. Wave A, alongside AI workflow rollout 4a and 4c. |
| Starts after | AI workflow rollout batch 3 is merged |
| Class | Neutral for users. Workspace runs, screening, and the inbox behave as on `main`. |
| Paid runs | None |
| Needs the owner | Merge, and running the migration |

## Goal

Create the shared index and fill it twice a day from every board Rolewatch already knows, using the adapters that exist. Nothing reads the index yet. This block is the base every later prompt writes into.

## Read first

- `collect`, `collect_boards`, and `_normalize` in `server/rolewatch/collector.py`, and `ADAPTERS`, `posting_key`, and `ats_identity_key` in `server/rolewatch/boards/__init__.py`.
- `source_run` in `server/rolewatch/worker.py`. It reads one workspace's watched boards, filters titles by the brief, and preserves known Workday requisitions. The crawl reads every listed title instead.
- `identity_keys`, `resolve_job_identity`, `ingest_posting`, and `lock_board_for_write` in `server/rolewatch/store.py`, and the `sources`, `job_sources`, and `jobs` tables in `server/rolewatch/migrations/baseline.sql`.
- `MIGRATIONS` in `store.py` and the existing modules under `server/rolewatch/migrations/`.
- `maintenance_tick`, `worker_loop`, and the lease functions in `worker.py` and `screening_runs.py`.
- `reserve_call` in `server/rolewatch/paid_usage.py`, for how the index workspace will be charged later.
- [Recovery and isolation](../ARCHITECTURE.md#recovery-and-isolation) and [Schema upgrades and backfills](../OPERATIONS.md#schema-upgrades-and-backfills).

## Build

1. **Schema.** Add a migration to `MIGRATIONS` that creates schema `rolewatch_index` with these tables. Workspace roles get `SELECT` only. Writes run in control transactions.
   - `sources`: id, kind, canonical URL (unique), employer name, origin (`workspace`, `harvest`, `discovery`, `feed`), state (`active`, `paused`, `retired`), consecutive failures, last complete read, last yield, created and updated times.
   - `openings`: id, canonical identity keys (`text[]`, indexed with GIN), title, employer, current version, state (`open`, `closed`), first seen, last seen, closed at, and `published_at` when the source gives one.
   - `posting_versions`: opening id, version digest, the whole standard posting as `jsonb` including `raw`, source id, seen at. `version_posting`, the repost-grouping key in `store.py`, Greenhouse pay reuse, and the known-requisition queries in `worker.py` all read `raw`, so an index posting must carry it exactly as a board read does.
   - `opening_sources`: opening id, source id, last seen, present on the last complete read.
   - `crawl_runs`: id, started, finished, state, and per-source counts in `run_steps` style rows so an interrupted crawl resumes.
2. **Index workspace.** The same migration inserts one row into `rolewatch_control.workspaces` with the subject `rolewatch:index`. Global paid work binds it, so `reserve_call` charges the existing ledger and the daily provider limits apply. Exclude it from signup caps, the admin workspace list, and screening.
3. **`server/rolewatch/index_store.py`.** The only module that writes `rolewatch_index`. It holds: register a source, record a source read, upsert a posting as a version of an opening (resolved through identity keys, reusing `identity_keys` from `store.py`), and close openings from a complete read. Name the closure guard `MAX_CLOSURE_SHARE` with a default of `0.5`: a read that would close more than that share of a source's open openings closes none and pauses the source for review.
4. **Seed.** A new `seed-index` command in `python -m rolewatch.pilot` reads every workspace's `sources` rows and every distinct ATS board in `job_sources` and `discovery_leads.board`, and registers each validated board once with origin `workspace`. Run it inside the control transaction and never copy workspace job data.
5. **Crawl.** A crawl run claimed like other worker work, through a lease, at two named UTC slots (`CRAWL_SLOTS = ("05:00", "17:00")`). It reads every `active` source through `collect_boards` with no title filter and passes known requisitions as `known_keys` so Workday fetches details only for new requisitions. Per-host concurrency is a named constant. A failed or partial read records the failure and preserves state. Five consecutive failures pause a source.
6. **Workspace boards keep working.** `source_run` is unchanged in this block. A board a user adds through the API is also registered in the index in the same transaction.
7. **Admin visibility.** Add counts to the existing admin page: active sources, open openings, openings first seen on the last crawl, and sources paused.

## Leave alone

- Workspace tables, `source_run`, discovery, title triage, and screening.
- Adapter behavior, apart from a function to list requisitions without a brief.
- Section 8 of AI workflows.

## Done when

- A database test with a disposable database runs a crawl over stubbed adapters and shows a new requisition creating an opening, a changed posting creating a version, a missing requisition closing only after a complete read, and a partial read closing nothing.
- A test shows a read that would close more than `MAX_CLOSURE_SHARE` closes nothing and pauses the source.
- A test shows a workspace-role connection can read and cannot write `rolewatch_index`, and the index workspace never appears in screening claims.
- An interrupted crawl resumes from its saved steps without reading finished sources again.
- A database test shows a posting read by the crawl and the same posting read from a watched board yield an identical `posting_versions` payload, so ingesting either into a workspace gives the same job row and version.
- The unit, database, and browser suites pass.

## Impact evidence

The crawl result on a restored local database: sources registered by the seed, sources read completely, openings found, crawl duration, and requests per host at peak. State that no workspace table changed.

## Owner actions

**Before merge**

- None.

**After merge**

- None.

**At deploy**

- Run the migration with `python -m rolewatch.pilot migrate` before deploying the API and worker.
- Run `python -m rolewatch.pilot seed-index` once.
- Watch the first two crawls on the admin page. The rollback is pausing every source, which stops the crawl without touching workspaces.

## Stop and report if

- Seeding needs a read of workspace job content beyond board URLs and requisitions.
- A crawl of the seeded registry cannot finish inside the gap between the two slots.
