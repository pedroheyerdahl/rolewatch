# 3e. Verification and preferred employers

| | |
|---|---|
| Pull request title | Starts with `3e - ` |
| Batch | 3, prompted with 3a to 3d and 3f |
| Starts after | Batch 2 is merged |
| Class | Failure path only |
| Paid runs | Page fetches, verification of every preferred-employer result, and baselines, capped at \$4 |
| Needs the owner | A current hosted database restored locally, and confirmation of about 40 lead labels |

## Goal

Give the page reader and preferred-employer selection benchmark targets and baselines, and stop the reader from recording a code defect as an unavailable page.

## Read first

- `verify_pages` in `server/rolewatch/web_postings.py` (line 177) and `_verify_web_leads` in `server/rolewatch/discovery_leads.py`.
- `search_companies` in `server/rolewatch/preferred.py` (line 36).
- `employer_leads` in `server/rolewatch/jobgether.py`, which marks leads with `needs_offer_match`.
- [Verification](../AI_WORKFLOWS.md#54-verification-and-the-page-reader), [lead sources](../AI_WORKFLOWS.md#53-preferred-employers-and-other-lead-sources), and [publishers and aggregators](../AI_WORKFLOWS.md#31-publishers-and-aggregators).

## Build

1. **Target `page_reader`.** One case is a lead, the pages fetched for it, and their links. `run` calls `verify_pages` with a fetch function that serves the saved pages. The reference is the exact opening (title, employer, publisher), a closure, or nothing. The primary errors are a missed original and a wrong closure. The secondary error is a false verified opening. The scorecard also reports turns used and cost per verified opening.
2. **Page reader dataset.** The target module's own entry point, `python -m rolewatch.evals.targets.page_reader --build DIR`, selects about 40 leads from `discovery_leads` into `data/evals/page-reader/`: employer sites, ATS pages, listing indexes, reposts, closed roles, and at least eight leads marked `needs_offer_match`. It fetches each through `get_live_pages` with `--cache` and writes a review file with the production outcome as the proposed reference. The owner confirms or corrects each row, and only confirmed rows are scored.
3. **Synthetic page panel.** Add `server/tests/fixtures/page_reader_eval.json` with about 12 synthetic pages covering the same kinds, record it, and commit the recording.
4. **Target `preferred_selection`.** One case is a company, the brief, and saved search results. `run` calls the selection model. The target module reads the owner's preferred employers and publisher evidence from a read-only snapshot. It then calls the same company search and shortlist function used by production, with `--cache`, and saves the selection payloads to `data/evals/preferred-selection/`. Production owns run state and discovery usage.
   - Production verifies only the results Luna selected, so its outcomes cannot label the rest. The builder fetches every result in each saved pool and runs it through `verify_pages`, in batches, with `--cache`.
   - Each result's reference is `verified`, `not an opening`, or `unknown` when the page could not be read. An unknown result is never counted for or against a shortlist.
   - The primary error is a verified opening left out of the shortlist. The secondary error is a result passed on that is not an opening.
   - Add a committed synthetic panel, `server/tests/fixtures/preferred_selection_eval.json`, with about 8 companies whose search results are labeled `verified` or `not an opening`. Include a namesake company, a wrong requisition, and a closed page. Record it and commit the recording. The panel guards this step until the job index rollout removes it.
5. **Specific errors.** `verify_pages` catches `Exception` around the model call (lines 235 to 237). Catch `APIError`, `PaidUsageLimit`, `ModelRefusalError`, `ValueError`, `TimeoutError`, and `OSError`, and let anything else raise. Add a unit test for each side.

## Leave alone

- `_PAGE_PROMPT`, the grounding checks, and the publisher chain.
- Board adapters.
- Jev lead ranking, which is retired, and Exa Decisions, which block 6c covers.
- A generic aggregator interface.

## Done when

- Both synthetic panels replay in CI.
- A unit test shows a `KeyError` inside the reader raises, and an `APIError` still marks the batch unavailable.
- Both private datasets exist under `data/evals/`.

## Impact evidence

Baseline scorecards for both targets, with the number of confirmed reference rows behind the page reader figures.

## Owner actions

**Before merge**

- Restore a current hosted database locally.
- Confirm or correct every row in the page reader review file. Unconfirmed rows are not scored.

**After merge**

- Run Model regression on `main` with `check=record`, `target=page_reader`. Download the recording artifact and commit its contents as `server/tests/fixtures/recordings/page_reader/` in a follow-up pull request.
- Run Model regression on `main` with `check=record`, `target=preferred_selection`. Download the recording artifact and commit its contents as `server/tests/fixtures/recordings/preferred_selection/` in a follow-up pull request.
- Skip either run if that recording was made locally and is already committed.

**At deploy**

- No migration. The page reader raises on a code defect, where it used to record an unavailable page.

## Open follow-up

- On the next hosted search with a `page_reader` call, inspect the production worker logs for that run. Confirm the call succeeded and check for exceptions. Two Batch 3 smoke searches completed discovery without exercising the call, so this check is still open.
- Recover the original private `page-reader`, `preferred-selection`, and `3e-cache` directories from a backup into the primary checkout’s ignored `data/evals/`, if available. If the originals are unavailable, rebuild the datasets and review the new references before scoring them. See [Batch 3 recovery status](results/batch-3-follow-up.md).

## Stop and report if

- Fewer than 25 of the selected leads still return a page.
- The owner's review file has unconfirmed rows. Report the baseline on confirmed rows only and say how many remain.
