# idx-4b. Long-tail extractors

| | |
|---|---|
| Pull request title | Starts with `idx-4b - ` |
| Batch | idx-4. Runs beside idx-3a, idx-4a, and idx-4c. |
| Starts after | idx-1 is merged (it is). It does not wait for idx-4a. |
| Class | Behavior-changing for the index |
| Paid runs | Extractor generation on a fixed site set, capped at \$10 |
| Needs the owner | Merge |

## Goal

Read careers sites that have no supported ATS and no `JobPosting` markup. The current practice is to have a model write a deterministic extractor once per site, run that extractor on every crawl, and ask the model again only when a drift check fails. Model cost then scales with sites and breakages, not pages. [Kadoa](https://kadoa.com/blog/how-ai-is-changing-web-scraping-2026)

## Read first

- `verify_pages` in `server/rolewatch/web_postings.py`. Its grounding rules (title in the headline, employer and one duty present literally) are the acceptance check for extracted postings.
- `index_store.py`, idx-1's closure rules, the misses idx-2b writes under `data/evals/index-misses/`, and idx-4a's record of sources with no adapter if idx-4a has merged.

## Build

1. **Extractor spec, not code.** The model writes a declarative extractor per site: the listing URL, pagination, the selectors or JSON paths for title, location, URL, and description, and whether the page needs rendering. Rolewatch executes the spec with a fixed interpreter. No model-written code runs.
2. **Step `extractor_writer`.** A typed input (the site's listing page and one detail page, trimmed to named lengths) and a typed output (the spec). Listed in `ai_steps`.
3. **Fixtures and drift.** When a spec is accepted, save the extracted openings from that read as the site's fixture. On each crawl, a read whose count falls past `MAX_CLOSURE_SHARE`, or whose postings fail the grounding check, marks the spec drifted, closes nothing, and queues regeneration. A regenerated spec must reproduce the still-live openings from the fixture before it replaces the old one.
4. **Rendering.** Pages that need JavaScript render through a headless browser with a per-host cap. The browser is a dependency of the worker image only.
5. **Eval target `extractor_writer`.** A committed panel of about 15 saved synthetic sites and a private set of real sites: employer careers sites behind idx-2b's misses that no adapter and no `JobPosting` markup reads, plus idx-4a's queue once it exists. Primary error: a live opening missed. Secondary error: a non-opening extracted.

6. **Hand-off with idx-4a.** idx-4a records a source with no adapter, and this prompt reads it. Whichever of the two merges second connects that record to the extractor queue, so neither waits for the other.

## Leave alone

- ATS adapters and the `jsonld` kind.

## Done when

- Unit tests run the interpreter on saved pages, show a drifted read closing nothing, and show a regenerated spec rejected when it loses a fixture opening.
- The `extractor_writer` panel replays in CI.
- The unit and database suites pass.

## Impact evidence

The `extractor_writer` scorecard, sites onboarded, openings they add per crawl, drift rate over 14 consecutive crawls, and generation cost per site.

## Owner actions

**Before merge**

- Give the agent an OpenAI evaluation key.

**After merge**

- Run Model regression on `main` with `check=record` and `target=extractor_writer`, and commit the recording under `server/tests/fixtures/recordings/extractor_writer/` unless it was recorded locally.

**At deploy**

- Deploy the worker image with the headless browser. The rollback is pausing sources of kind `extracted`.

## Stop and report if

- Fewer than half of the sites in the private set get a spec that passes the grounding check.
