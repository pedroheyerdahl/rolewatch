# 6b. Time-zone eligibility decided in code

| | |
|---|---|
| Batch | 6, prompted with 6a, 6c, and 6d |
| Starts after | Batch 5 is merged |
| Class | Behavior-changing experiment. It merges only if the gate adopts it. |
| Paid runs | Paired runs, capped at \$2 |
| Needs the owner | The gate decision |

## Goal

Test whether extracting a stated time-zone range as a structured finding, and comparing it with the residence in code, fixes the time-zone failures without new false drops.

## Read first

- `Eligibility` and `eligibility_result` in `server/rolewatch/graph.py`, and `WORK_OPTIONS_RULES`.
- The time-zone contrast pairs in the challenge set, and the location section of [measurements.md](measurements.md).
- [Experiment procedure](README.md#experiment-procedure) and the [impact gate](../AI_WORKFLOWS.md#76-impact-gate).

## Build

1. Add `TIME_ZONE_POLICY = "model"` in `graph.py` and list it in `ai_steps`.
2. Add an optional field to a work option for a required location range, as UTC offsets with its quote. When the policy is `code`, the prompt asks the model to fill it and to leave the eligibility verdict for that option unknown, and `eligibility_result` decides from the range.
3. Add one table of UTC offsets per country. A country that spans several zones is inside the range when any of its zones is. A required overlap in working hours is never a location range.

## Measure

Run `screening_assessment` and the composed `screening` target on the challenge set, the panel, and the development cases, paired with a shared `--cache`. This changes the assessment prompt and schema, so the candidate arm makes new calls. Report the time-zone pairs, every changed case, and cost.

## Adopt when

Every time-zone contrast pair passes, and no case outside them newly fails.

## Leave alone

- Every other eligibility rule.
- The Jev early-exclusion questions, unless the Jev route is the default. Then apply the same extraction there.

## Stop and report if

- The schema change moves results on cases that mention no time zone.
- The step's baseline scorecard is older than the last change to that step. Rerun the baseline first.
