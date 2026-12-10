# idx-4g. Workday daily dataset

| | |
|---|---|
| Pull request title | Starts with `idx-4g - ` |
| Batch | idx-4. Follows idx-4e. |
| Starts after | idx-4e is merged (it is, as PR 396). Build step 0 runs before any code. |
| Class | Neutral for users |
| Paid runs | None. Location reads for new openings run under the existing index facts budget. |
| Needs the owner | Import scope decided (every site in the file); storage, then merge |

## Goal

Raise Workday coverage toward the [coverage gate](README.md#coverage-gate) by using a free daily Workday dataset to find and update postings. Our own Workday reads confirm closures and fill what the dataset lacks.

## Why

Full evidence: [results/idx-4g.md](results/idx-4g.md).

idx-4e's rolling crawl (PR 396) did not raise recall. After deploy on 2026-12-09, 2 of 5,615 Workday sites finished in 44 minutes. The 429s are Cloudflare managed challenges (`cf-mitigated: challenge`), not rate limits. They came at about one request per 30 seconds per IP, and even from a home IP. Pacing cannot fix them. Disguising the client as a browser is out of scope (rule 8, polite crawling).

On 2026-12-09 we tested the alternatives:

| Route | Result |
|---|---|
| [Stapply's Workday dataset](https://data.stapply.ai/sources/workday) (CC0, daily Parquet) | 1.09M postings from 5,388 companies, 99.9% with descriptions. 437 of the 651 Workday openings users found are in the Dec 9 file (67%), all with descriptions. This is file membership, not recall: see [Membership is not recall](results/idx-4g.md#membership-is-not-recall). |
| Public job pages (JSON-LD) | 43% challenged, against 53% for the listing API, from the same IP. Seven pages loaded when the listing call failed. Advertised sitemaps can list job URLs without the listing API, but are often partial. |
| Exa contents | 17% of 100 recent Workday pages returned text (pages render in JavaScript). |
| TheirStack | More jobs than ours, but about \$1,100 a month for all of Workday, and its location tags are not where a job hires. |

## Read first

- [idx-4e](idx-4e-workday-coverage.md), `server/rolewatch/boards/workday.py` (including `confirmed_closures` and the adapter's identity), the Workday run and `save_read` in `index_crawl.py`, and `index_store.py`.
- `workday_` in `server/rolewatch/boards/facts.py`.
- Rules 6 (closures need a complete read) and 7 (aggregators are leads) in the [README](README.md#what-every-prompt-assumes).
- Stapply's manifest and field list at `data.stapply.ai/sources/workday`.
- The Codex reviews of this plan on PR 402, which compared the Dec 8 and Dec 9 files.

## Build

0. **Evidence before code.** Mostly done on 2026-12-09 ([step 0 results](results/idx-4g.md#step-0-results)). Two items remain before code: the field origins below, and the gap sample from the proxy IPs. The dry-run counts were rerun with native requisition IDs. Pin each file you use by its hash.
   - **Fields.** Name each field's origin: copied from Workday's own payload, or derived by Stapply. Location and remote tags derived by Stapply never set board facts, because Rolewatch reads hiring area itself. For each field `workday_` reads (remote type, primary and additional locations, country, time type), record where the file carries it, whether the importer can rebuild it from a Workday-origin field, and what stays unknown. The Dec 9 file has no `jobPostingInfo` object. 46,195 rows carry `raw.remoteType`, and 163,474 carry a top-level `workplace_type`. A derived workplace label stays unknown, never an employer-confirmed fact.
   - **Dry-run import.** Run the full file through normal identity resolution without writing. Count:
     - new source presences, openings and versions,
     - openings eligible for a location read.

     Report the counts twice: for the whole file, and for sites already registered. On Dec 9, 660,395 rows were on registered boards and 424,929 were not. The owner sets the import scope, storage and read budget from these counts.
   - **Read capacity.** Our paced reads serve three queues: closure checks, sites missing from the file, and new postings on covered sites. Price all three together for each import scope, from measured successful reads per day. On Dec 8 to Dec 9 there were 26,685 closure candidates at full scope, or 17,275 on registered boards. The ceiling at 10 IPs and one request per 30 seconds is 28,800 attempts a day. Measure how many candidates one read resolves together: a site's full listing read settles all of that site's candidates at once, where a detail read settles one. Use that to pick, per site, the cheaper way to check. Propose a schedule that gives every queue a share, so gap discovery keeps moving.
   - **Complement sample.** On a bounded sample of boards, compare three ways of finding postings the file lacks: one newest-first listing page, the advertised sitemap, and a full listing read. Score each by verified live openings the file lacks per worker-hour, and report its requests.
1. **File reader.** Once a day, after a new file is published, stream it in row groups, so the worker never holds 650 MB in memory. Add one Parquet reader dependency.
   - **Rows are sightings of Workday postings.** Each row's URL is the employer's own Workday posting, so the row is that posting, seen through the dataset. The dataset is not its publisher.
   - **Identity.** Use the requisition the live detail adapter saves (`jobPostingInfo.jobReqId`, the file's `requisition_id`) when present. That native ID is authoritative. A URL can carry a revision suffix the native ID lacks: Walmart's saved key ends in `r-2729682`, while its file URL yields `r-2729682-1`, and URL-only matching missed 2,900 present board and key pairs. The URL-derived ID is never stored as an equivalent identity key, because the adapter can cut it short: at WVU Medicine, `JR26-51933` and `JR26-33311` both yield `jr26`, and 2,236 native IDs on that host share it. The store merges openings on any overlapping key, so such an alias would collapse unrelated jobs. 189 host-scoped URL aliases in the Dec 9 file map to several native IDs.
     - A row with a native ID matches only on that ID, corroborated by an exact canonical posting URL when one is stored.
     - A row without one (19,424 on Dec 9) falls back to an exact canonical URL match.
     - A URL-derived alias is used only for a row without a native ID, and only when it maps to exactly one native ID across the file and the index. A shortened alias never joins conflicting native IDs. An existing opening keyed only by an ambiguous legacy alias needs a URL or native-ID corroboration before it is reused.
     - **Fix the shared write path first.** `store.identity_keys` still derives the shortened ATS alias from the posting URL on direct crawls. Apply the same native-ID rule there, so the crawl and the file key a posting the same way and no new collapse can form.
     - **Then repair the openings that already hold several native IDs** (5 on Dec 9, holding 294, 37, 31, 3 and 2 keys). `unmerge_opening` can't do it: the largest have no `opening_merges` provenance, and `repair_split_links` only fixes workspace links after a split. Write a one-time reconstruction instead. It splits each record into one opening per native key, rebuilt from its saved postings and versions, and preserves workspace decisions on the opening each decision referred to. Until that runs, the records are isolated: the importer never matches into them.
     - **As built (2026-12-09).** The URL key keeps the requisition as the URL writes it, uncut (`Adapter.url_requisition`), instead of dropping URL keys. In production, an uncut URL token equals another posting's native ID 0 times across 31k Workday presences, so it can't join two requisitions, and a row without a native ID still finds its posting by URL. Only crawl targets use the cut ID. The workday_feed migration (38) splits each opening whose Workday postings share no key into one opening per group of postings that do, keeping keys from recorded merges. In production that splits 4 openings (293, 36, 30 and 2 keys); the other key-holding openings are recorded model merges and stay.
     - **Verify** by replaying both a file import and a direct crawl against the repaired state. Use the adapter's identities. The opening's native ATS key is host, tenant and requisition. The site belongs to the source presence. A job that moves to another site on the same host is the same opening, never a new one or a closure.
   - **Observation order.** Each row carries its own observation time (`fetched_at`), not the import time. A sighting older than the presence's latest authoritative read or closure changes nothing. A closed presence reopens only on a newer sighting. When the order can't be established, only a fresh read of our own reopens it. The Dec 9 file held 162 rows last fetched on Dec 7.
   - **Saving.** A file read only adds and refreshes. Save new postings, new versions and sightings through `index_store`. Unchanged rows only refresh their sighting, written in batches. Store `raw` in the shape `workday_` reads, from Workday-origin fields only.
   - **Registration.** Register sites the registry lacks only within the scope the owner set in step 0.
2. **Closures stay authoritative.** A file never closes anything.
   - A present posting on a site in today's file, whose requisition the file lacks, becomes a closure candidate. A site whose file rows fall below the existing drop guard against our present postings counts as not read that day, so it yields no candidates. On Dec 9, two sites held 176 and 169 present postings but only a handful of file rows. Our own index holds the previous state, so no copy of yesterday's file is kept.
   - Our Workday reads check candidates through the existing detail read and `confirmed_closures`. An alternate live URL for the same requisition keeps it open.
   - **Checks happen on demand (owner, 2026-12-09).** Our measured capacity, about 9,100 successful Workday requests a day, can't check every drop. Each day about 17k to 27k jobs drop. Settling them per site saves only about 10% across the full file: an estimated 24,098 requests for 26,696 candidates, before retries. So a candidate is checked when it matters:
     - first, when it passes a workspace's cut;
     - next, when it sits in an inbox.

     The check joins the front of the Workday queue, and screening never waits for it, because a challenged read can rest for up to 30 minutes. A check that confirms a closure removes the job through the normal closure path. Capacity left over checks the rest, newest first. Report the number of open but unchecked candidates each day, because they hold cut slots until checked.
   - An unchecked or unresolved candidate keeps its prior state. One that reaches an inbox unresolved shows "may be closed" under Things to confirm. It is never hidden.
   - A posting seen by our crawl after the file's snapshot is never a candidate because of that file.

   On Dec 8 to Dec 9, about 29k requisitions dropped from sites still in the file. In a sample of 100 checked across hosts, 93 were closed and 5 still accepted applications. Of those 5, 3 had moved to another site on the same host.
3. **Complement reads.** Our paced Workday run keeps three jobs, in this order:
   - closure candidates that passed a cut or sit in an inbox,
   - sites missing from the file,
   - new postings on covered sites since the snapshot, by the method step 0's sample favors,
   - the remaining closure candidates.

   Report whether the daily queue finishes. On Dec 9, 3,203 registered boards were outside the file. `workday_pace` already logs requests and challenges per IP. Leave Workday boards that users add alone.
4. **Stops.** The reader registers a stop (`workday_feed_stale`) in the stops register when no new file arrives for 48 hours. The run registers a stop when a candidate that passed a cut or sits in an inbox goes unchecked for more than 2 days, or when a site missing from the file goes unread for more than 7 days. Neither queue can stall silently.
5. **Bench.** Two parts, each with one owner:
   - **`index_coverage`** already scores recall against the found-time window. Split its Workday figures into feed-only, crawl-only, both and the union, on the same denominator, and give freshness by read path.
   - **`workday_feed`** is a new eval target that judges a candidate file before it feeds the index. Rerun it on a later file or another Workday dataset. It takes dated, hash-pinned files and a pinned `user_finds` cohort. It reports:
     - membership: a reference counts only if it is in a file dated within its found-time window,
     - the share of matched rows with a description,
     - boards covered,
     - churn between two files,
     - the checked sample of drop candidates.

   `workday_feed` needs a committed synthetic fixture for its unit test. Real files and `user_finds` stay under `data/evals/`.
6. **Docs.** Describe the feed, closure candidates, the stops and the rollback in OPERATIONS. Add Stapply to the job index section of the architecture doc.

## Leave alone

- Other source kinds, the Workday adapter's parsing, and Workday boards that users add.

## Done when

- Step 0's field origins, dry-run counts and complement sample are in the pull request, and the owner has set the import scope.
- Tests extend the existing Workday read and closure cases in `server/tests/db/test_job_index.py`. Add regression cases for:
  - a dropped job that is still live,
  - a job that moved to another site on the same host,
  - a crawl sighting newer than the file's snapshot,
  - an older file sighting after a newer confirmed closure, which must not reopen it,
  - an unchecked candidate that passes a cut, which is queued first and stays visible,
  - a live job whose URL ID has a revision suffix its native ID lacks (the Walmart case), which must match and never become a candidate,
  - two WVU rows with different native IDs and the same short URL alias, which must stay two openings,
  - one native ID on two career sites of the same tenant, which stays one opening.
- `workday_feed` runs on the fixture in the unit suite, and on real files with its report attached.
- Two consecutive `user_finds` scorecards after deploy show Workday feed-only, crawl-only, both and union recall from `index_coverage`.

## Owner actions

**Before merge**

- Decided 2026-12-09: import every site in the file, about 1.05M new openings, 5.7 to 7.7 GB, and about \$95 of one-time location reads ([step 0 results](results/idx-4g.md#step-0-results)). Confirm the volume size before the import. Production already uses 7.55 GB of PostgreSQL. Closed history is kept, so the size has to cover ongoing growth as well as the import ([storage](results/idx-4g.md#storage)). This brings forward the [storage decision](README.md#open-decisions-for-the-owner) pinned for 2026-12-29.

- Decided 2026-12-09: the production PostgreSQL volume grew from 20 to 40 GB (about \$3 a month). Railway restarted PostgreSQL to resize it, despite its docs, so the next resize goes outside crawl windows.

**At deploy**

- Migration 38 (workday_feed). The feed starts only when the owner sets `ROLEWATCH_WORKDAY_FEED=on` on the worker. The rollback is setting it to `off`. Closure candidates then stay open until our reads check them.

## Stop and report if

- The file stops updating daily, its license changes from CC0, or its terms forbid this use.
- An on-demand check stays overdue for more than 2 days, or a missing site goes unread for more than 7 days, as the stops in step 4 track. Report the throughput, and don't buy egress without the owner.

The background backlog of unchecked candidates is expected. Report how it grows each day, but it never stops the import.
