# 3c. Title triage

| | |
|---|---|
| Pull request title | Starts with `3c - ` |
| Batch | 3, prompted with 3a, 3b, and 3d to 3f |
| Starts after | Batch 2 is merged |
| Class | Behavior-changing: the batch cap |
| Paid runs | Baseline and the batch sweep, capped at \$2 |
| Needs the owner | Pre-filter board snapshots, blind title labels, and the gate decision on the cap |

## Goal

Give title triage a benchmark target and a baseline, record its usage, and cap how many titles one model reply decides.

## Read first

- `triage_titles` in `server/rolewatch/graph.py` (line 419) and `board_title_filter` in `server/rolewatch/worker.py` (line 49).
- [Title triage](../AI_WORKFLOWS.md#51-title-triage) and the title tables in [measurements.md](measurements.md).

## Build

1. **Target `title_triage`.** One case is one board: its unseen titles and the triage brief. `run` calls `board_title_filter` with an in-memory source and applies the returned filter to the titles. That function owns batching and failure handling and does no database work, so the target exercises what the worker runs. Replay the entire board batch for operational cost and latency.
2. **Builders and references.** Use the target module's own entry point, `python -m rolewatch.evals.targets.title_triage --build DIR`, to build private board cases in `data/evals/title-triage/` from raw listing snapshots taken before any title is filtered. Freeze title IDs, detail locators, the unseen set and the brief at capture time. Use an offline capture of the normal board read if historical receipts lack these fields. Include titles with no job row.
   - Draw a seeded sample from the unseen titles before either arm runs. Label from the title and brief alone, blind to both decisions and later outcomes. A `protected` title warrants a read, including ambiguous titles. A `wasted` read is one the title clearly rules out. Count protected drops and wasted forwards over the labeled sample and report coverage.
   - Separately audit a seeded random slice of the union of both arms' drops, including shared drops. Fetch the original descriptions using the frozen locators and review them against the brief. Report audited drops, confirmed opportunities each arm lost, and unavailable descriptions. An unavailable read stays unknown. This audit runs outside the production path and its spend is separate.
   - Report failed batches, calls, tokens, cost, latency and forwarded titles across the full boards. Estimate downstream cost from detail reads and assessments triggered, stating unit costs. Add a synthetic panel of about 60 titles across three briefs, including generic and adjacent titles, a customer success title against a data engineering brief, and an empty avoid list.

3. **Usage.** `triage_titles` discards the usage that `invoke_screening` returns. Return it and include it in the payload of the board's run step.
4. **Batch cap.** Add `TITLE_TRIAGE_BATCH` in `worker.py`, where `board_title_filter` reads it, default `0` for one call per board, and list it in `ai_steps` under `title_triage`. In `board_title_filter`, decide titles in batches of that size when the cap is positive and record each batch's decisions as it completes. A failed batch passes its own titles through and leaves the other batches decided.
5. **Sweep.** On the private board cases, pair `--set worker.TITLE_TRIAGE_BATCH=50`, `100`, and `200` against the uncapped baseline with a shared cache. Set the default to the value the gate selects, in this pull request. Keep `0` for one call per board when no value passes.
6. **Recording.** Name the synthetic panel `server/tests/fixtures/title_triage_eval.json`. Record it at the chosen default, and commit it. The CI replay step picks it up.

## Leave alone

- `TITLE_TRIAGE_PROMPT` and the brief projection.
- The Jev title comparison in `jev.py`. Block 4c covers it.
- Whether triage draws on the daily screening allowance.

## Done when

- A unit test shows that one failed batch of three leaves two batches decided and passes only the failed batch's titles through.
- A unit test shows the target makes three provider calls for a 120-title case at a batch size of 50.
- The board's run step carries triage tokens. A fixture where both arms drop an opening before its detail fetch shows that title in the quality sample and eligible for the drop audit even with no job row.
- The synthetic panel replays in CI.

## Impact evidence

The baseline scorecard, and one paired scorecard per batch size showing protected titles dropped, wasted titles forwarded, failed batches, all-in cost including downstream, and latency. State which value the gate selects and why.

## Owner actions

**Before merge**

- Provide the pre-filter board snapshots, and label the seeded title sample blind.
- Decide the batch cap from the sweep scorecards.

**After merge**

- Run Model regression on `main` with `check=record`, `target=title_triage`. Download the recording artifact and commit its contents as `server/tests/fixtures/recordings/title_triage/` in a follow-up pull request. Skip this if the recording was made locally and is already committed.

**At deploy**

- No migration is expected. State it if one is needed.
- If the default cap changed, each board makes more triage calls, and those draw on the daily screening allowance. Check `title_triage` calls and failed batches on the first searches. The rollback is setting `TITLE_TRIAGE_BATCH` back to `0`.

## Stop and report if

- Fewer than 20 boards have complete pre-filter inputs, or labels or detail locators are missing for an entire outcome group. Collect fresh snapshots before selecting a default.
- Every capped arm drops a protected title that the uncapped baseline keeps.
