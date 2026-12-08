# idx-3c. Public employment services

| | |
|---|---|
| Pull request title | Starts with `idx-3c - ` |
| Batch | idx-3, prompted with idx-3a, idx-3b, and idx-3d. Wave C, alongside AI workflow rollout 6a to 6c. Merges after 6a, then adds its source kind to `board_facts` on rebase. |
| Starts after | idx-2 is merged |
| Class | Neutral for users. New sources feed only the index. |
| Paid runs | None |
| Needs the owner | API keys and acceptance of each feed's terms |

## Goal

Add national vacancy feeds. They carry local and public-sector jobs that never reach an ATS board, and they are free or keyed and published for reuse. Add every feed with an open or keyed API, not only the countries current users live in.

## Read first

- [Publishers and aggregators](../AI_WORKFLOWS.md#31-publishers-and-aggregators).
- `index_store.py` and the source registry from idx-1.
- Known feeds to start from: Sweden's [Arbetsförmedlingen](https://arbetsformedlingen.se/other-languages/english-engelska/about-the-website/apis-and-open-data), Norway's [NAV feed](https://navikt.github.io/pam-stilling-feed), Germany's [Jobsuche endpoints](https://github.com/bundesAPI/jobsuche-api), [Finland](https://tyomarkkinatori.fi/en/instructions-and-support/partners/interfaces-for-job-postings), [Taiwan](https://data.gov.tw/en/datasets/44062), USAJobs, France Travail, and EURES.

## Build

1. **One adapter per feed**, as a source kind with its own module under `server/rolewatch/boards/`. Each maps the feed's fields into the standard posting and `source_facts`, reads incrementally where the feed supports it, and identifies the crawler as the feed's terms require.
2. **Publisher rule.** When a feed item links an employer posting, the item is a lead to that posting and enters through the normal resolution path. When it does not, the feed is the publisher and the item becomes an opening whose URL is the feed's own page for it.
3. **Terms.** Each adapter's module docstring names the feed's terms page and any attribution it requires. A feed whose terms forbid this use is listed in the pull request and not built.
4. **Feed list.** Search for every national employment service with an open or keyed vacancy API and list them in the pull request with their terms and volume. Build the ones that need no key in this prompt, and the keyed ones whose keys the owner supplies.

## Leave alone

- ATS adapters, screening, and discovery.

## Done when

- Each adapter has unit tests on a saved response, including an item with an employer link and one without.
- The unit suite passes.

## Impact evidence

Per feed: openings in one crawl, the share that resolved to an employer posting, the share already in the index, and requests per crawl.

## Owner actions

**Before merge**

- Register for the keyed feeds the pull request lists, accept their terms, and give the agent the keys.
- Confirm that users should see feed-only openings, which have no employer posting.

**After merge**

- None.

**At deploy**

- Set each feed's key on the worker. A feed without its key is skipped. The rollback is pausing sources by kind.

## Stop and report if

- A feed's terms forbid storing or showing its items.
