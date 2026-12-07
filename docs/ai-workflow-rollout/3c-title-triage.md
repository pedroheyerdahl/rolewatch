# 3c. Title triage

| | |
|---|---|
| Batch | 3, prompted with 3a, 3b, and 3d to 3f |
| Starts after | Batch 2 is merged |
| Class | Behavior-changing: the batch cap |
| Paid runs | Baseline and the batch sweep, capped at \$2 |
| Needs the owner | A current hosted database restored locally, and the gate decision on the cap |

## Goal

Give title triage a benchmark target and a baseline, record its usage, and cap how many titles one model reply decides.

## Read first

- `triage_titles` in `server/rolewatch/graph.py` (line 419) and `board_title_filter` in `server/rolewatch/worker.py` (line 49).
- [Title triage](../AI_WORKFLOWS.md#51-title-triage) and the title tables in [measurements.md](measurements.md).

## Build

1. **Target `title_triage`.** One case is one board: its unseen titles and the triage brief. `run` calls `board_title_filter` with an in-memory source and applies the returned filter to the titles. That function owns batching and failure handling and does no database work, so the target exercises what the worker runs. Each title has a reference taken from full-posting outcomes:
   - `protected`: the posting was applied to, restored, or screened with primary work on target.
   - `wasted`: the posting was excluded for different primary work.
   - `unknown`: everything else.

   The primary error is a protected title dropped. The secondary error is a wasted title forwarded. The scorecard also reports unknown titles forwarded, failed batches, calls, tokens, cost, latency, and downstream cost as forwarded titles times `--downstream-usd`, which defaults to the latest measured screening cost per posting.
2. **Builders.** `--build DIR` writes board cases from the workspace database into `data/evals/title-triage/`, using titles that have a posting. Add a committed synthetic panel, `server/tests/fixtures/title_triage_eval.json`, with about 60 titles across three briefs. Include a brief with an empty avoid list, a customer success title against a data engineering brief, generic titles such as "Engineer II", and adjacent specialties that must pass.
3. **Usage.** `triage_titles` discards the usage that `invoke_screening` returns. Return it and include it in the board receipt.
4. **Batch cap.** Add `TITLE_TRIAGE_BATCH` in `worker.py`, where `board_title_filter` reads it, default `None` for one call per board, and list it in `ai_steps`. In `board_title_filter`, decide titles in batches of that size and record each batch's decisions as it completes. A failed batch passes its own titles through and leaves the other batches decided.
5. **Sweep.** On the private board cases, pair `--set worker.TITLE_TRIAGE_BATCH=50`, `100`, and `200` against the uncapped baseline with a shared cache. Set the default to the value the gate selects, in this pull request. Keep `None` when no value passes.
6. **Recording.** Record the synthetic panel at the chosen default, and commit it. The CI replay step picks it up.

## Leave alone

- `TITLE_TRIAGE_PROMPT` and the brief projection.
- The Jev title comparison in `jev.py`. Block 4c covers it.
- Whether triage draws on the daily screening allowance.

## Done when

- A unit test shows that one failed batch of three leaves two batches decided and passes only the failed batch's titles through.
- A unit test shows the target makes three provider calls for a 120-title case at a batch size of 50.
- The board receipt carries triage tokens.
- The synthetic panel replays in CI.

## Impact evidence

The baseline scorecard, and one paired scorecard per batch size showing protected titles dropped, wasted titles forwarded, failed batches, all-in cost including downstream, and latency. State which value the gate selects and why.

## Stop and report if

- Fewer than 20 boards have both saved triage decisions and postings to serve as references.
- Every capped arm drops a protected title that the uncapped baseline keeps.
