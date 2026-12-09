# 3b. Screening sample and challenge set

> The decisions set supersedes this block's original screening gate.

| | |
|---|---|
| Pull request title | Starts with `3b - ` |
| Batch | 3, prompted with 3a and 3c to 3f |
| Starts after | Batch 2 is merged |
| Class | Data and fixtures. No production code. |
| Paid runs | Baseline on the challenge set, capped at \$1 |
| Needs the owner | A current hosted database restored locally |

## Goal

Produce the two datasets block 5 decides with: a fresh traffic sample with an employer-balanced subset for quality review, and a synthetic challenge set of contrast pairs for the failures seen so far.

## Read first

- The history loader in `server/rolewatch/evals/targets/screening.py`.
- `server/tests/fixtures/screening_eval.json` for the fixture schema, including evidence groups.
- [Datasets and references](../AI_WORKFLOWS.md#74-datasets-and-references) and the location and screening tables in [measurements.md](measurements.md).

## Build

1. **Sample builder.** Add a `build(args)` function to the screening target, with its own entry point in the target module:

   ```sh
   python -m rolewatch.evals.targets.screening --build ../data/evals/screening-sample \
     --workspace <uuid> --size 300 --seed 1
   ```

   - Freeze the workspace and the latest 30-day window. Draw up to 300 distinct first-assessment events uniformly without replacement, including structured-fact exits. Keep the actual frequency of employers and repeated descriptions. Rechecks and previously reviewed opening families are outside the population. Record counts by employer and route outcome before and after exclusions, including inputs unavailable for replay.
   - Mark the full draw as the **traffic sample**. Derive a **quality subset** from it in seeded order, with at most three cases per employer and one per description digest. Record both memberships so each arm runs a case only once. Use the full draw for cost, early-exit share and latency. The capped subset answers the quality question.
   - Store the saved input unchanged, event ID, employer group, production result and any user decision with its reason. Print each cohort's case and employer counts and the exclusion mix. Report missing-input coverage alongside traffic estimates.

2. **Challenge set.** Add `server/tests/fixtures/screening_challenge.json` in the panel's schema with synthetic postings and profiles. Write at least two pairs for each contrast below. In each pair, one posting establishes the conflict and its twin only resembles it. Every exclusion lists the evidence groups it must cite.

   Set `"split": "challenge"` on every challenge case and give both cases in each contrast pair the same `"group"`, unique to that pair. The impact gate uses `split` to detect new challenge failures and counts distinct `group` values as independent evidence.

   | Contrast | Must exclude | Must stay visible |
   |---|---|---|
   | Residence | A stated hiring boundary that omits the residence country | An office address, or a location on a posting that is not marked remote, naming another country |
   | Remote posting locations | A posting its board marks remote, with a location list of named countries that omits the residence country | The same posting with an unplaced Remote label, with a description that states a broader hiring area, or with a hybrid alternative whose geography is unclear |
   | Authorization | A citizenship or right-to-work requirement the profile lacks | The same country named only as a worksite |
   | Attendance | A weekly office day when only remote is allowed | Quarterly or occasional travel |
   | Time zone | A requirement to be located inside a range that excludes the residence | A required overlap in working hours |
   | Skill | A missing skill stated as required | The same skill stated as preferred |
   | Pay | A cap below the minimum that applies to this candidate | A band for another market, or an ambiguous range |
   | Duty | A mandatory duty the user declined, such as on-call | The duty described as optional or shared |
   | Employment | An internship or payroll-only role with no contractor route | A role that offers both |
   | Headquarters | An employer based outside the selected regions | A worksite outside them for an employer inside |
   | Work | Avoided work as the primary deliverable | The same tool or domain as supporting context |

3. **Baseline and recording.** Run the Luna route on the challenge set with `--record tests/fixtures/recordings/screening_challenge`, and commit the recordings. Model regression caps a run at 120 provider calls and \$1, so keep the set within both. In `results/3b.md`, list the challenge cases the Luna route fails together with the cases the committed screening panel baseline fails, and say for each whether a Luna-side change left on the `screening-eval-iteration` branch at `1a32c73` targets it.

## Leave alone

- Production modules.
- The existing panel and its recordings.
- Labels for the sample. Block 5 reviews disagreements and a sample of agreements.

## Done when

- The sample directory exists under `data/evals/` and Git ignores it.
- The builder is deterministic for a fixed window, seed and snapshot. A fixture with one high-volume employer retains its sampled events in the traffic sample and at most three in the quality subset.
- The challenge set replays in CI.

## Impact evidence

The sample statistics printed by the builder, and the challenge baseline scorecard. List every challenge case the Luna route fails today. Those are known baseline failures and are the reference for block 5. For each one, say whether a Luna-side change left on the `screening-eval-iteration` branch at `1a32c73` targets it. The owner decides from that list which of those changes to bring back.

## Owner actions

**Before merge**

- Restore a current hosted database locally, and copy the 24 reviewed postings to `data/evals/screening-reviewed-24/`.

**After merge**

- Run Model regression on `main` with `check=record`, `target=screening`, `dataset=tests/fixtures/screening_challenge.json`, `engine=luna`. Download the recording artifact and commit its contents as `server/tests/fixtures/recordings/screening_challenge/` in a follow-up pull request. Skip this if the recording was made locally and is already committed.
- Read `results/3b.md` and decide which Luna-side changes from `screening-eval-iteration` to bring back. Each one returns as its own pull request with a paired scorecard.

**At deploy**

- None. No production code changes.

## Stop and report if

- The quality subset has fewer than 150 replayable cases or fewer than 60 employers, or missing inputs make the observed traffic mix unrepresentative. Report the counts and when inputs are retired.
- The local database is the December 1 snapshot. The sample needs current data.
