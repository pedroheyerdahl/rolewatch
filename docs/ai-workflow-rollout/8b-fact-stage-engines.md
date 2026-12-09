# 8b. Engine for the application form stage

| | |
|---|---|
| Pull request title | Starts with `8b - ` |
| Batch | 8 |
| Starts after | Block 7, its location follow-ups (board-only places and area lists), and the screening label refresh have merged, and the decisions-set baseline has been rerun on `main` after them |
| Class | Behavior-changing experiment |
| Paid runs | Paired runs, capped at \$3 |
| Needs the owner | The gate decision, per stage |

## Goal

Test Jev as the engine for the closed questions in the application form stage.

The description stage is out of scope. The December 9 normalization benchmark already ran Jev on the description's location facts: it missed or got wrong 28 of 42 hiring areas and claimed modes from company-wide lines, against 7 for Luna. The location read now runs at index time on Luna through Batch, and its cost is owned by [idx-4d](../job-index-rollout/idx-4d-cheaper-location-reads.md). [idx-4c results](../job-index-rollout/results/idx-4c.md#reader-benchmark)

## Read first

- The step `application_requirements` in `server/rolewatch/boards/application.py`.
- `evaluate` in `server/rolewatch/jev.py`, and the Jev design rules in [tooling](../AI_WORKFLOWS.md#6-tooling).
- The scorecard from block 6b.
- [Experiment procedure](README.md#experiment-procedure).

## Build

1. **Application requirements.** Add a `jev` engine: one request per form, one yes-or-no question per form question and requirement kind, so a question can state several, and one country question for each requirement found. The state is the form's questions only.
2. The engine's cutoff is a named constant listed in `ai_steps`. An answer below the cutoff leaves the fact `unstated` for that source.
3. A Jev failure raises like the default engine's, so the worker retries it. It does not fall back to the other engine inside the step.

## Measure

Run `application_facts` on the incident set and the private fact sample, three independent runs each, each run pairing baseline and candidate on its own `--cache` so repeats never share a reply. Reverse option order on a tenth of the cases. Report per-fact errors, run agreement, cost per posting, and latency. If adopted, run the composed `screening` target on the incident and challenge sets and report the decisions-set numbers.

## Adopt when

No fact newly missed or wrong on the incident set, run agreement at least as high as the baseline, and cost per posting lower by 30% or more.

## Leave alone

- `check`, the fit step, the description fact stage, and the fact schema.
- The rule text of the application requirements.

## Owner actions

**Before merge**

- Give the agent the OpenAI and AI Gateway evaluation keys.
- Before the candidate runs, record the gain it must deliver and its p95 ceiling.
- Decide from the scorecard.

**After merge**

- None when the panels were recorded locally. For each missing recording, run Model regression on `main` with `check=record`, `target=application_facts`, `dataset=tests/fixtures/posting_facts_eval.json`, and `overrides` naming the engine, and commit it under `server/tests/fixtures/recordings/<target>_<engine>/`.

**At deploy**

- None while the default is unchanged. If adopted, set `AI_GATEWAY_API_KEY` on the worker and `ROLEWATCH_JEV_DAILY_CALL_LIMIT` on the API and the worker before the deploy. Saved application facts are read again as postings are screened. State the estimated cost. The rollback is reverting the engine constant.

## Stop and report if

- A form does not fit Jev's context window. Report the form and its size.
- An answer flips between repeats on an incident case. Report the case and the probabilities.
