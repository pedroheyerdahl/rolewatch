# 4d. Jev lead scoring for discovery

| | |
|---|---|
| Pull request title | Starts with `4d - ` |
| Batch | 4, prompted with 4a, 4b, and 4c |
| Starts after | Batch 3 is merged |
| Class | Behavior-changing experiment. It merges only if the gate adopts it. |
| Paid runs | Paired runs, capped at \$2 |
| Needs the owner | The gate decision |

## Goal

Test whether scoring leads against the brief with Jev, and showing the planner the highest-scoring ones first, verifies more eligible openings for the same inspection budget.

## Read first

- The lead query and payload in `run_search_agent` in `server/rolewatch/discovery.py`. It shows the planner up to 64 leads ordered by state and query.
- The `discovery_run` and `discovery_planner` targets from block 3d.
- [Experiment procedure](README.md#experiment-procedure) and the [impact gate](../AI_WORKFLOWS.md#76-impact-gate).

## Build

1. Add `LEAD_ORDER = "recent"` in `discovery.py` and list it in `ai_steps`.
2. When it is `jev`, score each candidate lead's title and excerpt against the brief in one Jev request per step, and order the leads in the planner payload by that score.
3. A Jev failure keeps the current order and records the reason on the run step.

## Measure

Run `discovery_run` with the owner's brief twice, close together, on one `--cache` directory: the baseline, then `--set discovery.LEAD_ORDER=jev`. Report verified openings, eligible openings, inspections used, the share of inspections that verified, and cost by step.

## Adopt when

More eligible openings are verified for the same inspection budget, and cost per eligible opening does not rise.

## Leave alone

- The planner prompt and its budgets.
- Which leads are eligible to be shown.

## Owner actions

**Before merge**

- Give the agent the evaluation keys this experiment needs: OpenAI, AI Gateway, and Exa. Without them it cannot run the paired scorecard and stops.
- Before the candidate run, record the gain the candidate must deliver and its p95 ceiling.
- Decide from the scorecard: adopt, or keep the default.

**After merge**

- None. This candidate runs only against live search, so it has no committed panel. A unit test with a stubbed reply covers it.

**At deploy**

- None while the default is unchanged. If adopted, set `AI_GATEWAY_API_KEY` on the worker and `ROLEWATCH_JEV_DAILY_CALL_LIMIT` on the API and the worker before the deploy. The rollback is reverting the default of `LEAD_ORDER`.

## Stop and report if

- The two runs differ in the searches they issued by more than a quarter. The comparison is confounded, so report it as inconclusive.
- The step's baseline scorecard is older than the last change to that step. Rerun the baseline first.
