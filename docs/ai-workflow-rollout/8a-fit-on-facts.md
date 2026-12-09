# 8a. Fit on facts

| | |
|---|---|
| Pull request title | Starts with `8a - ` |
| Batch | 8 |
| Starts after | Block 7, its location follow-ups (board-only places and area lists), and the screening label refresh have merged, and the decisions-set baseline has been rerun on `main` after them |
| Class | Behavior-changing experiment |
| Paid runs | Paired runs, capped at \$3 |
| Needs the owner | The gate decision |

## Goal

Test whether the fit step can judge target work, declined duties, and missing skills from the posting's facts in place of the whole description.

## Read first

- The `fit` node and its prompt in `server/rolewatch/graph.py`, and the `screening_fit` target.
- `primary_work`, `mandatory_duties`, `required_skills`, and `preferred_skills` in `PostingFacts`.
- [Experiment procedure](README.md#experiment-procedure).

## Build

1. Add `FIT_CONTEXT = "description"` in `graph.py` and list it in `ai_steps`.
2. When it is `facts`, the fit payload carries the title, the four fact fields as quoted statements, the brief, and the profile facts. It carries no description.
3. Every quote the fit result cites must be one of the supplied statements. Check that in code.

## Measure

Run `screening_fit` and the composed `screening` target on the panel, the challenge set, and the incident set, paired with a shared `--cache`. Report false drops and missed conflicts by criterion, Recommended and question parity, input tokens, and cost per posting.

## Adopt when

No challenge case newly fails, false drops do not rise, and cost per fit call falls by 30% or more.

## Leave alone

- The fact stages and `check`.
- The fit rules' wording.

## Owner actions

**Before merge**

- Give the agent the OpenAI evaluation key.
- Before the candidate run, record the gain the candidate must deliver and its p95 ceiling.
- Decide from the scorecard: adopt, or keep the default.

**After merge**

- None when the panels were recorded locally. For each missing recording, run Model regression on `main` with `check=record`, `target=screening_fit`, and `overrides=graph.FIT_CONTEXT=facts` or `graph.FIT_CONTEXT=description`, and commit it under `server/tests/fixtures/recordings/screening_fit_<value>/`. Record the composed `screening` panels in separate runs.

**At deploy**

- None while the default is unchanged. If adopted, the policy version changes. Follow the stop-before-start procedure, and state the re-screening cost. The rollback is reverting the default of `FIT_CONTEXT`.

## Stop and report if

- A fit error traces to a statement the description fact stage missed. Report the case and the passage. The fix belongs to that stage.
- The step's baseline scorecard is older than the last change to that step. Rerun the baseline first.
