# 8b. Engines for the fact stages

| | |
|---|---|
| Pull request title | Starts with `8b - ` |
| Batch | 8, prompted with 8a, 8c, and 8d |
| Starts after | Batch 7 is merged |
| Class | Behavior-changing experiment |
| Paid runs | Paired runs, capped at \$3 |
| Needs the owner | The gate decision, per stage |

## Goal

Test Jev as the engine for the closed questions in the application and description fact stages. Each stage is decided separately.

## Read first

- The step `application_requirements` in `server/rolewatch/boards/application.py` and the fact groups in `server/rolewatch/description_facts.py`.
- `evaluate` in `server/rolewatch/jev.py`, and the Jev design rules in [tooling](../AI_WORKFLOWS.md#6-tooling).
- The scorecards from blocks 6b and 6c.
- [Experiment procedure](README.md#experiment-procedure).

## Build

1. **Application requirements.** Add a `jev` engine: one request per form, one yes-or-no question per form question and requirement kind, so a question can state several, and one country question for each requirement found. The state is the form's questions only.
2. **Description facts.** Add a `jev` engine for the `work_options` and `application_requirements` groups: choice and yes-or-no questions over selected passages, with the quote taken from the passage that decided each answer. The open groups (`duties_and_skills` and `primary_work`) stay on the generative engine.
3. Each engine's cutoff is a named constant listed in `ai_steps`. An answer below the cutoff leaves the fact `unstated` for that source.
4. A Jev failure raises like the default engine's, so the worker retries it. It does not fall back to the other engine inside the step.

## Measure

Run `application_facts` and `description_facts` on the incident set and the private fact sample, paired with a shared `--cache`, three runs each. Reverse option order on a tenth of the cases. Report per-fact errors, run agreement, cost per posting, and latency. Then run the composed `screening` target on the incident and challenge sets with each adopted engine.

## Adopt when

For each stage on its own: no fact newly missed or wrong on the incident set, run agreement at least as high as the baseline, and cost per posting lower by 30% or more.

## Leave alone

- `check`, the fit step, and the fact schema.
- The rule text of each fact group.

## Owner actions

**Before merge**

- Give the agent the OpenAI and AI Gateway evaluation keys.
- Before the candidate runs, record the gain each stage must deliver and its p95 ceiling.
- Decide per stage from its scorecard.

**After merge**

- None when the panels were recorded locally. For each missing recording, run Model regression on `main` with `check=record`, the stage's target, `dataset=tests/fixtures/posting_facts_eval.json`, and `overrides` naming the engine, and commit it under `server/tests/fixtures/recordings/<target>_<engine>/`.

**At deploy**

- None while the defaults are unchanged. If a stage is adopted, set `AI_GATEWAY_API_KEY` on the worker and `ROLEWATCH_JEV_DAILY_CALL_LIMIT` on the API and the worker before the deploy. Saved facts for that step are read again as postings are screened, and the job index's saved description facts become due again under idx-4c's digest rule. State the estimated cost of both. The rollback is reverting that stage's engine constant.

## Stop and report if

- A group's facts do not fit Jev's context window. Report the group and its size.
- An answer flips between repeats on an incident case. Report the case and the probabilities.
