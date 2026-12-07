# 3b. Screening sample and challenge set

| | |
|---|---|
| Batch | 3, prompted with 3a and 3c to 3f |
| Starts after | Batch 2 is merged |
| Class | Data and fixtures. No production code. |
| Paid runs | Baseline on the challenge set, capped at \$1 |
| Needs the owner | A current hosted database restored locally |

## Goal

Produce the two datasets block 5 decides with: an unbiased sample of real screening inputs that no one has tuned against, and a synthetic challenge set of contrast pairs for the failures seen so far.

## Read first

- The history loader in `server/rolewatch/evals/targets/screening.py`.
- `server/tests/fixtures/screening_eval.json` for the fixture schema, including evidence groups.
- [Datasets and references](../AI_WORKFLOWS.md#74-datasets-and-references) and the location and screening tables in [measurements.md](measurements.md).

## Build

1. **Sample builder.** Add a `build(args)` function to the screening target, reached with `--build DIR`:

   ```sh
   python -m rolewatch.evals screening --build ../data/evals/screening-sample \
     --workspace <uuid> --size 300 --seed 1
   ```

   - Draw uniformly at random from first assessments that used a model and still have their saved input. Rechecks are excluded.
   - Keep at most three cases per employer and one per description digest.
   - Exclude every URL in `data/evals/screening-reviewed-24/` when that directory exists.
   - Each case stores the saved input envelope unchanged, the employer as its group, the production result, and any user decision with its reason. It carries no label.
   - Print how many eligible assessments existed, how many groups the sample covers, and the share that production excluded.
2. **Challenge set.** Add `server/tests/fixtures/screening_challenge.json` in the panel's schema with synthetic postings and profiles. Write at least two pairs for each contrast below. In each pair, one posting establishes the conflict and its twin only resembles it. Every exclusion lists the evidence groups it must cite.

   | Contrast | Must exclude | Must stay visible |
   |---|---|---|
   | Residence | A stated hiring boundary that omits the residence country | A careers-page label or office address naming another country |
   | Authorization | A citizenship or right-to-work requirement the profile lacks | The same country named only as a worksite |
   | Attendance | A weekly office day when only remote is allowed | Quarterly or occasional travel |
   | Time zone | A requirement to be located inside a range that excludes the residence | A required overlap in working hours |
   | Skill | A missing skill stated as required | The same skill stated as preferred |
   | Pay | A cap below the minimum that applies to this candidate | A band for another market, or an ambiguous range |
   | Duty | A mandatory duty the user declined, such as on-call | The duty described as optional or shared |
   | Employment | An internship or payroll-only role with no contractor route | A role that offers both |
   | Headquarters | An employer based outside the selected regions | A worksite outside them for an employer inside |
   | Work | Avoided work as the primary deliverable | The same tool or domain as supporting context |

3. **Baseline and recording.** Run the Luna route on the challenge set with `--record tests/fixtures/recordings/screening_challenge`, and commit the recordings.

## Leave alone

- Production modules.
- The existing panel and its recordings.
- Labels for the sample. Block 5 adjudicates only the disagreements.

## Done when

- The sample directory exists under `data/evals/` and Git ignores it.
- The builder is deterministic for a given seed and database.
- The challenge set replays in CI.

## Impact evidence

The sample statistics printed by the builder, and the challenge baseline scorecard. List every challenge case the Luna route fails today. Those are known baseline failures and are the reference for block 5.

## Stop and report if

- Fewer than 150 eligible assessments from at least 60 employers still have their saved input. Report the counts and when inputs are retired.
- The local database is the December 1 snapshot. The sample needs current data.
