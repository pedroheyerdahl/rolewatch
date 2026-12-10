# idx-2b. Coverage bench

| | |
|---|---|
| Pull request title | Starts with `idx-2b - ` |
| Batch | idx-2, prompted with idx-2a, idx-2c, and idx-2d. |
| Starts after | idx-1 is merged |
| Class | Tooling |
| Paid runs | Audit panel queries and page resolution, capped at \$25 |
| Needs the owner | A fresh licensed sample and evaluation keys |

## Goal

Measure how close the index is to every job posted, after every crawl. No complete list of jobs exists, so the bench estimates coverage from independent samples. Its misses are the input to the source discovery agent in idx-4a, and its numbers decide the cutover in idx-6 and the cadence in idx-7.

## Read first

- `server/rolewatch/evals/`, its target interface, and [the benchmark process](../AI_WORKFLOWS.md#7-benchmark-process).
- The `discovery_run` target from AI workflow rollout 3d. Its verified openings are what per-user search finds.
- `index_store.py` from idx-1.

## Build

1. **Target `index_coverage`.** A case is one reference opening with its source sample, country, occupation family, and posting date. `run` looks it up in the index by identity keys, then by employer, title, and location. The scorecard reports recall overall and by sample, country, occupation family, and source kind, plus freshness and crawl spend.
2. **Samples**, each built by its own entry point `python -m rolewatch.evals.targets.index_coverage --build <sample> DIR`:
   - `user_finds`: openings verified by per-user discovery in the last 30 days, read from workspace tables inside a control transaction. Only identity keys, employer, title, location, and dates are written to `data/evals/`. A find counts as found only when the index held the opening open within 24 hours after per-user search found it, and otherwise fails as `not_open_when_found`. This is the cutover baseline.
   - `licensed`: a fresh sample from the licensed vendor, filtered to postings first seen in the last 7 days. The vendor's terms decide what may be stored, and it stays under `data/evals/`.
     TheirStack query (its support's advice, 2026-12-10): `POST /v1/jobs/search` with `discovered_at_gte` and `discovered_at_lte` set to one day, `property_exists_or: ["final_url"]` and `is_closed: false`, and `limit: 140` (the default is 25), one page per day, so each of the 7 days contributes the same number of records. Within a day TheirStack returns the newest postings first, which is acceptable because a one-day window holds no older backlog. Without those two filters, 511 of 980 records in the first purchase linked only to LinkedIn or Indeed and 137 had closed, and both cost credits for nothing. `final_url` can still point at a job board, a government job bank or a recruiter (the first purchase had SEEK, XING, MyCareersFuture and HelloWork listings), so the loader scores a record only when its link is on an ATS host, on the employer's domain (`company_domain`), or on a careers host checked by hand in `EMPLOYER_CAREERS_HOSTS` (for employers whose records name a division or clinic, such as La Poste and Hirslanden), and only when the link names one opening: an ATS requisition, or else a page that carries exactly one schema.org JobPosting whose `validThrough` has not passed (the index's own expiry rule). The build fetches each such page once and caches the posting's deadline in the sample's `checked/postings.json`, so careers home pages, signup pages, gone pages and expired postings drop out on evidence, not on URL words, and a later build sees a cached deadline pass. So the licensed sample measures ATS postings and structured-data postings only: an employer page that describes one opening without JobPosting markup (IVB's, for example) is unscored, and the scorecard says so beside the unscored hosts. A page that can't be read isn't cached and is retried on the next build. Every other link is counted by host under `unscored_links`, which the scorecard reports beside recall. A country with open records but no reference is listed under `unmeasured_countries`, and its row in the scorecard's country breakdown names the sample that left it unmeasured beside what other samples measured there (all 400 Brazil records in the first purchase lacked `final_url`). Buy a sample filtered to that country (`job_country_code_or`) rather than read it as covered. For Workday, filter `url_domain_or: ["myworkdayjobs.com", "myworkdaysite.com"]`, plus `company_domain_or: [employer domain]` for one employer. A tenant host such as `acme.wd5.myworkdayjobs.com` matches nothing, and `myworkdaysite.com` adds about 2,400 jobs a week. Check a filter with `POST /v1/jobs/search/count` (1 credit) before paying for records.
   - `audit`: a fixed panel of queries, one per country and occupation family, run against Google Jobs through a SERP API and against Adzuna. Resolve a random sample of results to the employer's own posting through the existing page reader. Count only resolved openings. Name the panel size and sample share as constants.
3. **Capture and recapture.** For each country and occupation family where two samples overlap, report the Lincoln-Petersen estimate of total openings (first count times second count divided by overlap) and the index's share of it. Report the overlap size so small cells are not over-read.
4. **Freshness.** Median and p90 hours between a posting's `datePosted` or `published_at` and the first crawl that saw it, per source kind.
5. **Spend.** Crawl requests and paid provider dollars per crawl from the index workspace's ledger rows.
6. **Misses.** Write every unresolved miss as a lead file under `data/evals/index-misses/` with its employer and URL, for idx-4a.
7. **Schedule.** The worker runs the `user_finds` sample after each crawl and stores the scorecard. The `licensed` and `audit` samples run weekly by default. Both cadences are named constants.

## Leave alone

- The index, the crawl, and every production step.

## Done when

- A unit test runs the target on a synthetic panel of references against a seeded disposable database and reports recall, freshness, and a capture-recapture estimate with known answers.
- A second run with `--cache` makes no provider calls.
- The unit and database suites pass.

## Impact evidence

The first full scorecard for all three samples, with recall by country, occupation family, and source kind, and the cost of the audit run.

## Owner actions

**Before merge**

- Buy a fresh licensed sample from TheirStack or Coresignal covering at least one week of new postings worldwide, and place it under `data/evals/licensed/`. Record the vendor's storage terms in the pull request.
- Give the agent evaluation keys for OpenAI, Exa, the SERP API, and Adzuna, each with a spending cap.

**After merge**

- None.

**At deploy**

- Set the SERP API and Adzuna keys on the worker for the scheduled audit run, with daily call limits. The rollback is unsetting them, which skips the audit sample.

## Stop and report if

- The licensed vendor's terms forbid storing the sample for comparison.
- Fewer than 30 resolved openings per country exist in the audit panel for most countries. Report the panel size needed.
