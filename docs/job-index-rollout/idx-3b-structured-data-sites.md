# idx-3b. Structured-data sites

| | |
|---|---|
| Pull request title | Starts with `idx-3b - ` |
| Batch | idx-3, prompted with idx-3a, idx-3c, and idx-3d. Wave C, alongside AI workflow rollout 6a to 6c. Merges after 6a, then adds its source kind to `board_facts` on rebase. |
| Starts after | idx-2 is merged |
| Class | Neutral for users. New sources feed only the index. |
| Paid runs | None |
| Needs the owner | Merge |

## Goal

Cover careers sites and job boards that run no supported ATS but publish schema.org `JobPosting` markup. Google for Jobs requires that markup, so most serious publishers emit it, and it can be read without a model.

## Read first

- `_structured_job_detail`, `MissingPostingSchema`, and the Teamtailor adapter in `server/rolewatch/boards/career.py`, which already parse `JobPosting` JSON-LD.
- Google's [JobPosting documentation](https://developers.google.com/search/docs/data-types/job-posting) for required fields, `validThrough`, and removal by 404 or 410.
- [Web Data Commons](https://webdatacommons.org/structureddata/) schema.org extractions, which list domains that publish `JobPosting`.

## Build

1. **Source kind `jsonld`.** A source is a domain and its sitemap URLs. A read lists posting URLs from the sitemaps (following sitemap indexes), fetches only URLs new since the last read plus a named share of known ones, and parses `JobPosting` JSON-LD with the existing parser.
2. **Domains.** Load domains from the newest Web Data Commons `JobPosting` extraction and from idx-2a's harvest where a non-ATS careers host appears. Validate each with one read and register those that yield at least one posting.
3. **Aggregator domains are leads.** A domain whose postings name a `hiringOrganization` different from the site owner on most postings is an aggregator. Its postings become leads for idx-4a, never openings.
4. **Closure.** An opening closes when its URL returns 404 or 410, when `validThrough` has passed, or when it leaves a complete sitemap read. A sitemap read that fails or shrinks past `MAX_CLOSURE_SHARE` closes nothing.

## Leave alone

- The ATS adapters, screening, and discovery.

## Done when

- Unit tests on saved sitemaps and pages cover a sitemap index, a page with valid markup, a page with markup missing required fields, an expired `validThrough`, and an aggregator domain.
- The unit suite passes.

## Impact evidence

Domains loaded, domains validated, openings added by one crawl, the share of those already in the index from an ATS source, and requests per crawl.

## Owner actions

**Before merge**

- None.

**After merge**

- None.

**At deploy**

- None. The rollback is pausing sources of kind `jsonld`.

## Stop and report if

- Most validated domains block anonymous sitemap reads.
