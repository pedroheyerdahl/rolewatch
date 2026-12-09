# idx-4g evidence: why Workday moves to a daily dataset

All of this was measured on 2026-12-09, before idx-4g was written. Every check was read-only.

## 1. Our Workday crawl after idx-4e

- **Before PR 396.** The index held 1.8% of the Workday openings users found. Of the 638 misses at sites we had registered, 591 were at sites that were never read completely. The cause was about 10k throttled responses an hour across the 10 proxy IPs. Discovery was not the problem: 5,009 Workday sites were already registered.
- **After PR 396** (per-IP pacing, rolling queue, deployed 15:34 UTC):
  - Each IP got about 2 to 10 successes and 1 to 4 throttled responses per 5 minutes, with the pace pinned at one request per 30 seconds.
  - 2 of 5,615 sites finished in 44 minutes.
  - At that rate, one full pass would take weeks.

## 2. What the 429s are

- **They are Cloudflare managed challenges, not rate limits.** The response carries `server: cloudflare` and `cf-mitigated: challenge`. The body is a "Security Check" page with `_cf_chl_opt`, and there is no `Retry-After`.
- **Pacing doesn't avoid them.** From a home IP, with no proxy, at one request every 2 seconds:
  - Python's `urllib` was challenged on about half its requests, with or without ALPN.
  - `curl` passed 3 of 3.

  The trigger is the client's TLS fingerprint, not its request rate.
- **The known workaround is out of scope.** Public projects get past this by imitating Chrome's TLS handshake. That is bot-detection evasion, which rule 8 excludes (polite crawling).

## 3. Routes tested

| Route | Test | Result |
|---|---|---|
| Exa contents | 100 recent Workday job URLs | 2 had cached text, and 17 had text on a live crawl. The other 81 came back empty, because the pages render in JavaScript. Cost \$0.02. |
| TheirStack | Counts by company and filter | More Workday jobs than ours for 11 of 13 fully read companies, about 236k Workday jobs a week from 12.3k companies. All of Workday is about 1M credits a month, roughly \$1,100 or more. Its country filter is where the job is located, not where it hires. |
| Public job pages (JSON-LD) | 30 URLs across 10 tenants, 3 s apart, plain `urllib`, home IP | 17 of 30 returned 200, and 13 (43%) were challenged. Every page that loaded had a JobPosting block with a description. |
| Listing API | The same 30 URLs, each tenant's listing endpoint | 14 of 30 returned 200, and 16 (53%) were challenged. |
| Stapply daily dataset | Full file, plus recall on users' Workday finds | Section 4. |

On public pages against the API:
- **Challenges vary within a tenant.** The same tenant passed and failed within minutes. Both routes passed on 10 URLs and both failed on 9.
- **Two tenants aren't behind Cloudflare.** Those answered 3 of 3 on both routes.
- **Pages need a job's link first.** The listing API gives links, and so do advertised sitemaps. A Codex check found readable sitemaps at 8 of 9 employers, including Kyndryl, which the file lacks. Seven of those sitemaps listed only 100 links, so sitemaps are often partial.

## 4. Stapply's Workday dataset

[Source](https://data.stapply.ai/sources/workday): CC0, one Parquet file a day.

### What the file holds

- **Size.** 1,085,324 rows from 5,388 companies, about 660 MB.
- **Descriptions.** 1,084,749 rows have a description.
- **Fields.** URL, requisition id, description, location, country, remote flags, `posted_at`, `fetched_at`, `is_stale`, and `application_deadline`.

### Freshness and closures

- **One snapshot.** 99.985% of rows were fetched between 00:07 and 01:46 UTC on Dec 9. The other 162 rows are one employer's, carried over from Dec 7. So `fetched_at` is the snapshot time, not when a row was last confirmed.
- **Old postings refetched.** Rows posted more than 60 days ago were refetched too (335,534 of 335,582).
- **`is_stale` means old, not closed.** All 44,919 stale rows were posted on 2025-05-22 or earlier.
- **`posted_at`.** It is a date only, and missing on 10% of rows. 30,134 rows were posted on Dec 8, and 122,924 in the last 7 days.
- **`application_deadline`.** It appears on 158,464 rows, many of them placeholders such as 9999-12-31.
- **Closures.** No field marks a closed job, so the only signal is a row that drops out of the next file. This test couldn't confirm that signal: the two-day oldest rows were mostly challenged or blank on Workday. idx-4g's step 0 checks it on two consecutive files.

### Membership of users' Workday finds

- **Matched:** 437 of 651 (67%), by host, site and requisition, allowing a revision suffix. Every match had a description.
- **Boards:** the finds came from 174 boards. 161 are in the file, and 125 had at least one match.
- **Not matched:** 214. Of these, 199 are on boards the file covers, and 15 are on 13 boards it lacks. Whether these are still open wasn't checked; some are probably closed.

Largest boards, by finds matched:

| Board | Matched / found |
|---|---|
| RTX (globalhr) | 63 / 117 |
| Hitachi | 90 / 104 |
| Leidos | 42 / 57 |
| GE Vernova | 13 / 38 |
| Otis | 25 / 33 |
| Amentum | 18 / 22 |
| AstraZeneca | 10 / 15 |

Boards missing from the file include AB InBev, BP, Havas, Mars, Kyndryl Professional, WFP and Diligent.

### Membership is not recall

- **What 67% measures.** It is file membership. A Codex review reproduced it (438 of 651) as a coverage signal.
- **Why it isn't a recall figure.** The 1.8% figure counts a find only if the index held the job open around when the user found it. A Dec 9 file can hold a job that would have arrived too late, and can lack one that has since closed.
- **The real comparison.** Dated, hash-pinned files against the same found-time window, with feed-only, crawl-only, both and union on one denominator. idx-4g's bench measures that.

### Closures: Codex's two-file check (Dec 8 to Dec 9)

- **Drops.** About 29k host, site and requisition sets dropped from sites still in the Dec 9 file.
- **The sample.** 100 dropped requisitions were checked, one per host, all on sites at or below the 50% closure guard:
  - 93 had closure signals,
  - 5 still accepted applications (`canApply=true`),
  - 2 couldn't be checked because robots rules excluded them.
- **The 5 live jobs.** 3 had moved to another site on the same host. The other 2 were missing from the employer's whole file and were still live.
- **What follows.** A drop is a reason to check a posting, never a closure. Closing on drops would remove live jobs, even though most drops are real closures.
- **Closure-check load.** Leaving out requisitions found under another site on the same host leaves 26,685 candidates at full scope, or 17,275 on registered boards. At 10 IPs and one request per 30 seconds, the ceiling is 28,800 attempts a day. The full-scope candidates plus one listing request for each of the 3,203 missing boards already come to 29,888.
- **Older misses.** Of 30 misses on covered boards Codex sampled, Workday showed closure signals for 26, and 4 stayed unresolved.

### Import size

- **Rows.** The Dec 9 file has 1,065,447 distinct host and requisition pairs with IDs.
- **Registered or not.** 660,395 rows sit on boards we already register, and 424,929 on boards we don't.
- **Our current Workday data.** Production holds 30,980 openings with a Workday ID.
- **What that means.** The earlier 650k and 2.6 GB estimate covered only registered boards. idx-4g prices the import from a dry run of the full file.

## 5. What this supports

- **The file as the Workday base.** It is free and open, has descriptions, and already holds 67% of finds, against 1.8% for our crawl.
- **Our reads stay authoritative for closures.** File drops become candidates that our reads check, and unchecked candidates stay open.
- **The gap reader is still open.** The candidates are one newest-first listing page, advertised sitemaps, and full reads, and each is measured in verified openings per worker-hour. 3,203 registered boards sat outside the Dec 9 file, so a daily finish is unproven.
- **Still unproven:** real recall under the found-time window, and the full import's size and cost. idx-4g's step 0 and bench measure both.

## Step 0 results

Measured on 2026-12-09, read-only, with nothing spent.

### Files

- **Only the latest file is hosted.** Dated paths return 404. idx-4g compares each file with what our index holds, so it never needs an older file.
- **The Dec 9 file.** sha256 `de59cbd4713ce9e8c17985b5060e3542c9196a5350c61d83ea86a8f7af6f0609`, 662,692,211 bytes, 1,085,324 rows. Of those, 1,085,029 parse as Workday postings under `ats_lead`.

### Dry-run identity matching

The run keyed each row the way the live adapter does: `posting_key` on the native `requisition_id` (`jobReqId`), stripped and lower-cased as `collector._normalize` does. 19,424 rows have no native ID and fall back to the URL-derived ID, which is also kept as an alias for every row. A row matches an opening when either key matches. The first run, on URL IDs only, missed matches such as Walmart's `r-2729682` against the URL's `r-2729682-1`. That case now matches through the native ID.

| | Registered sites | Every site in the file |
|---|---|---|
| Postings (one per site and key) | 658,786 | 1,082,908 |
| New presences | 631,113 | 1,055,235 |
| New openings (each needs one location read) | 628,953 | 1,052,689 |
| Matched, open | 29,745 | 30,131 |
| Matched, closed | 88 | 88 |
| Storage for new openings, at 5.4 to 7.3 KB | 3.4 to 4.6 GB | 5.7 to 7.7 GB |
| One-time location reads, at \$0.00009 each | about \$57 | about \$95 |

How the matches were found, for every site in the file:
- through both keys: 28,751,
- through the native ID only: 231,
- through the URL ID only: 1,237.

- **Storage per opening**, measured on 2,000 production Workday openings: about 5.4 KB for a new opening with one version, plus about 1 KB of index and TOAST overhead.
- **What production holds today:**
  - 5,615 Workday sources, of which only 229 have ever finished a complete read.
  - 31,980 openings with a Workday key.
- **The owner chose every site in the file.**

### Read capacity

- **Measured throughput.** Production's `workday_pace` logs from 15:45 to 17:45 UTC show 757 successful and 476 challenged requests across 10 IPs. That is about 9,100 successful requests a day, with 39% challenged.
- **The theoretical ceiling** is 28,800 attempts a day.
- **Closure checks.** Codex counted 17,275 to 26,685 closure candidates from Dec 8 to Dec 9. Today, only 251 of our own present postings, on 42 sites in the file, are missing from it under native IDs, against 3,260 under URL IDs. Settling those the cheaper way per site (one full listing read, or one detail read per candidate) takes 132 requests. The per-site saving on that small set does not carry over. Across the full file, Codex priced each still-present board at the cheaper of one detail read per dropped requisition, or one listing read per 20 current rows. That gave an estimated 24,098 requests for 26,696 candidates, about a 10% saving before retries. Both are estimated request counts, unlike the measured 9,100 successful requests a day above.
- **So checks run on demand,** as idx-4g step 2 describes.
- **Missing sites.** 3,203 registered sites are absent from the file, and only 95 of them have any presence in our index.

### Gap reader sample

- **Stopped early.** It ended after 12 requests from a home IP: 6 were challenged, including the reads of robots.txt.
- **The one board that answered** was a two-job board, and all three methods found the same 2 live jobs.
- **Next run.** The comparison runs from the proxy IPs during the build.

### Storage

- **Current use.** Production uses 7.55 GB in PostgreSQL (Codex, 2026-12-09) on a 20 GB volume.
- **The import.** Every site in the file adds 5.6 to 7.6 GB, which brings the total to about 13 to 15 GB.
- **Growth.** 31,375 host and requisition pairs were in the Dec 9 file but not the Dec 8 one. One transition doesn't establish a steady rate. At about 6 KB per opening it would add roughly 190 MB a day, and closed history is kept, so the volume would fill in about a month after the import.
- **What the volume needs.** It must cover that growth as well as the import. The options are a bigger volume (Railway Pro resizes live, at \$0.15 per GB-month) or retention of closed openings' text.

### Field origins (partial)

- **No `jobPostingInfo`.** The Dec 9 file has no `jobPostingInfo` object, which is where the Workday facts reader takes remote type, locations, country and time type.
- **What the file does have.** 46,195 rows carry `raw.remoteType`, and 163,474 have a top-level `workplace_type`.
- **Still to do.** The full field-by-field table is step 0's remaining item.
