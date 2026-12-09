# idx-4g. Workday daily dataset

| | |
|---|---|
| Pull request title | Starts with `idx-4g - ` |
| Batch | idx-4. Follows idx-4e. |
| Starts after | idx-4e is merged (it is, as PR 396). Build step 0 runs before any code. |
| Class | Neutral for users |
| Paid runs | None. The location reads for new openings run under the existing index facts budget. |
| Needs the owner | Storage decision before the first full import, merge |

## Goal

Hold Workday openings at the [coverage gate](README.md#coverage-gate) by importing a free daily Workday dataset as the base. Our own Workday crawl only fills what the dataset lacks.

## Why

Full evidence: [results/idx-4g.md](results/idx-4g.md).

idx-4e's rolling crawl (PR 396) did not raise recall. After deploy on 2026-12-09, 2 of 5,615 Workday sites finished in 44 minutes. The 429s are Cloudflare managed challenges (`cf-mitigated: challenge`), not rate limits. They came at about one request per 30 seconds per IP, and even from a home IP. Pacing cannot fix them. Disguising the client as a browser is out of scope (rule 8, polite crawling).

On 2026-12-09 we tested the alternatives:

| Route | Result |
|---|---|
| [Stapply's Workday dataset](https://data.stapply.ai/sources/workday) (CC0, daily Parquet) | 1.09M postings from 5,388 companies, 99.9% with descriptions. It held 437 of the 651 Workday openings users found (67%), all with descriptions. Our index held 1.8%. 161 of the 174 boards behind those finds are in it. |
| Public job pages (JSON-LD) | 43% challenged, against 53% for the listing API, from the same IP. Pages also can't find jobs, because each needs a job link from the listing first. |
| Exa contents | 17% of 100 recent Workday pages returned text (pages render in JavaScript). |
| TheirStack | More jobs than ours, but about \$1,100 a month for all of Workday, and its location tags are not where a job hires. |

## Read first

- [idx-4e](idx-4e-workday-coverage.md), `server/rolewatch/boards/workday.py`, the Workday run in `index_crawl.py`, and `index_store.py`.
- `workday_` in `server/rolewatch/boards/facts.py`.
- Rules 6 (closures need a complete read) and 7 (aggregators are leads) in the [README](README.md#what-every-prompt-assumes).
- Stapply's manifest and field list at `data.stapply.ai/sources/workday`.

## Build

0. **Evidence before code.** Download two consecutive daily files, and report:
   - **Closures.** The whole file is one snapshot: every row's `fetched_at` falls in the same two hours. `is_stale` means posted over a year ago, not closed. So the only closure signal is a row that drops out of the next file. Sample 100 dropped rows across tenants and check each on Workday, where reachable. Report how many are closed.
   - **Churn and timing.** Report rows added and dropped per day, and when each file is published.
   - **Fields.** Name each field's origin: copied from Workday's own payload, or derived by Stapply. Location and remote tags derived by Stapply never set board facts, because Rolewatch reads hiring area itself.

   Stop and report if dropped rows are mostly still open.
1. **File reader.** Once a day, after a new file is published, read it as a complete read of each Workday site it holds. Hand each site's rows to the existing per-site save path (`save_read` in `index_crawl.py`), the same one the Workday run uses. The file is another way to read a Workday site, not a new kind of source with its own saving or closing.
   - **Reading.** Stream the file in row groups, so the worker never holds 650 MB in memory. Add one Parquet reader dependency.
   - **Rows become Workday postings.** Each row's URL is the employer's own Workday posting, so the row is that posting, read through the dataset. The dataset is not its publisher. Key the row by the same identity as the Workday adapter (host, site, requisition), so the dataset and our crawl update one opening, never two.
   - **Saving.** Store `raw` in the shape `workday_` in `boards/facts.py` reads, from Workday-origin fields only.
   - **Registration.** Register every Workday site in the file that the registry lacks, through the existing registry path.
   - **Unchanged rows.** About a million rows arrive each day, and most are unchanged. As in the crawl, an unchanged row only refreshes its sighting, written in batches.
2. **Closures.** Closures stay with the existing save path and its drop-threshold rule. A requisition missing from a site's rows in the next file closes there. A site absent from the whole file, an unchanged file, and a missing file are no read, so nothing closes. The complement crawl's one-page reads are partial reads, so they never close anything either.
3. **Complement crawl.** Our Workday run keeps its pacing and reads only what the file lacks:
   - Sites missing from the latest file, read in full.
   - Sites in the file, read for one listing page per day, newest first. Details are fetched only for requisitions the index doesn't hold, to catch jobs posted after the snapshot.
   - The existing `workday_pace` log already reports requests and challenges per IP.

   Leave Workday boards that users add alone.
4. **Stops.** The reader registers a stop (`workday_feed_stale`) in the stops register when no new file arrives for 48 hours. It never fails silently. A site whose rows shrink past the drop threshold is already caught by the save path.
5. **Bench.** Two parts, each with one owner:
   - **`index_coverage`** already scores recall and freshness per source kind on the index. Split its Workday figures by read path: the file or the complement crawl.
   - **`workday_feed`** is a new eval target that judges a candidate file before it feeds the index. Rerun it on a later file, or on another Workday dataset. It takes one file, optionally the next day's file, and the latest `user_finds` Workday references. It reports:
     - recall, and the share of matches with a description,
     - boards covered,
     - churn between the two files,
     - the checked closure sample.

   `workday_feed` needs a committed synthetic fixture for its unit test. Real files and `user_finds` stay under `data/evals/`.
6. **Docs.** Describe the feed, its stop, and its rollback in OPERATIONS, and add Stapply to the job index section of the architecture doc.

## Leave alone

- Other source kinds, the Workday adapter's parsing, and Workday boards that users add.

## Done when

- The two-file evidence from step 0 is in the pull request.
- Tests extend the existing Workday read and closure cases in `server/tests/db/test_job_index.py` with a file read, including a site absent from the file. Add no parallel closure suite, because closures reuse the save path.
- `workday_feed` runs on the fixture in the unit suite, and on the real files with its report attached.
- Two consecutive `user_finds` scorecards after deploy show Workday recall and freshness from `index_coverage`, separately for the file and the complement crawl.

## Owner actions

**Before merge**

- Decide storage for about 650k new Workday openings (about 2.6 GB at 4 KB each). This brings forward the [storage decision](README.md#open-decisions-for-the-owner) pinned for 2026-12-29.
- Approve the one-time location reads for the new openings, under the existing `INDEX_FACTS_DAILY_USD`. At idx-4d's read cost that is about \$60 to \$75 in all. Each read holds about \$0.00046 until its batch settles, so one \$15 batch fits about 32k reads, and the next batch waits for it to settle. The backlog takes a few days if batches chain quickly, and up to three weeks if they don't.

**At deploy**

- The migration, if one is added. The rollback is pausing the dataset source, which returns the Workday run to full reads.

## Stop and report if

- Step 0 shows dropped rows are mostly still open, or the file stops updating daily.
- The dataset's license changes from CC0, or its terms forbid this use.
- The complement crawl's daily reads don't finish under the challenge rate. Report the throughput. Don't buy egress without the owner.
