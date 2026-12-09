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
- **Pages don't solve discovery.** A page needs the job's link first, and that link comes from the listing API.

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

### Recall on users' Workday finds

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

## 5. What this supports

- **The file as the Workday base.** It is free and open, has descriptions, and already holds 67% of finds, against 1.8% for our crawl.
- **Our crawl as the complement.** Its daily load shrinks to the boards the file lacks plus one newest-first page on covered boards. That load can finish at today's challenge rate.
- **No public-page reader.** Pages are challenged about as often as the API, and they can't find jobs.
- **Still unproven:** closures from dropped rows, and why the 199 unmatched finds on covered boards are missing. Step 0 and the `workday_feed` bench measure both.
