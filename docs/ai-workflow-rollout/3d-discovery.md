# 3d. Discovery

| | |
|---|---|
| Pull request title | Starts with `3d - ` |
| Batch | 3, prompted with 3a to 3c, 3e, and 3f |
| Starts after | Batch 2 is merged |
| Class | Behavior-changing: the planner's brief projection and, if the gate selects it, the search budget |
| Paid runs | Budget sweep and planner baseline, capped at \$6 |
| Needs the owner | The gate decision on the budget |

## Goal

Give discovery two benchmark targets and baselines, stop one bad planner reply from failing a run, and measure what the search budget buys.

## Read first

- `run_search_agent` in `server/rolewatch/discovery.py` (line 409). The planner payload is assembled from the database at each step and is not saved, so past steps cannot be rebuilt from saved run steps.
- `DISCOVERY_MAX_*` in `server/rolewatch/config.py` (lines 15 to 20).
- The disposable-database fixtures in `server/tests/db/`.
- [Adaptive discovery](../AI_WORKFLOWS.md#52-adaptive-discovery) and the discovery section of [measurements.md](measurements.md).

## Build

1. **Target `discovery_run`.** One case is a brief. `run` executes `discovery_run` against a disposable database seeded with that brief, with live Exa and a shared `--cache`, and returns the verified openings and the provider usage. While it runs, an observer in the target saves every `discovery_planner` request payload as a case file under `data/evals/discovery-planner/`, together with the saved search criteria its brief was built from. Every case declares the `discovery_planner` step, so the budget overrides in step 5 are accepted. The scorecard reports distinct verified openings, how many screening leaves visible, how many are eligible from the residence country, cost by step, and time to finish.
2. **Target `discovery_planner`.** One case is one saved planner payload and its search criteria. In `run_search_agent`, move the brief construction and the model call into two functions, `planner_brief(criteria)` and `plan_step(data, use_feedback)`, that the loop calls. `run` rebuilds the brief with `planner_brief` and calls `plan_step`, so a change to the projection or the prompt reaches the benchmark through the code production runs. Code scores it: every inspected ID and offer ID exists in the payload, budgets are respected, no query repeats an earlier one, and no query contains a profile detail beyond the work sought, level, and hiring geography. The primary error is an invalid or repeated action. Add a committed synthetic panel of about 12 payloads, `server/tests/fixtures/discovery_planner_eval.json`, record it, and commit the recording.
3. **Empty step on a bad reply.** In `run_search_agent`, treat a `ModelRefusalError` or a validation failure from the planner as a step with no queries, inspections, or lookups, and record the reason on the run step. Today only `PaidUsageLimit` and `APIError` are caught, so a refusal fails the run. Add a unit test.
4. **Planner projection.** The planner receives `exclude_local_payroll` and its prompt never uses it. The settings table assigns local payroll to screening. Remove the field from the `discovery_planner` entry in `STAGE_FIELDS`, and show a paired `discovery_planner` scorecard before and after. The candidate arm sends a different brief, so it must make new calls. A candidate arm served entirely from the cache means the change did not reach the target.
5. **Budget sweep.** With the owner's brief, run `discovery_run` in three arms close together on one cache directory: `--set discovery.DISCOVERY_MAX_SEARCHES=8` with `discovery.DISCOVERY_MAX_INSPECTIONS=24`, then 16 with 48, then the current 24 with 72. The loop reads these names in `discovery.py`, so the override goes there. `_FEEDBACK_QUERY_LIMIT` is derived from the search cap at import, so set `discovery._FEEDBACK_QUERY_LIMIT` to a quarter of the cap in each arm. Each scorecard reports the searches and inspections the run used, which shows the cap took effect. Report the incremental cost per additional eligible opening between arms. Change the defaults in this pull request only when the gate selects a different arm.

## Leave alone

- The loop, its run steps, and its recovery, apart from extracting the two functions.
- `PROMPT` and `_FEEDBACK_PROMPT`.
- Jobgether and Hacker News fetching.
- Jev lead scoring. Block 4d covers it.

## Done when

- A unit test shows a refused planner step yields an empty step and the run continues.
- The synthetic planner panel replays in CI.
- `data/evals/discovery-planner/` holds the payloads captured by the sweep.

## Impact evidence

The planner baseline, the paired planner scorecard for the projection change, and the three-arm sweep table with openings found, eligible openings, cost by step, incremental cost per additional eligible opening, and time to finish. State the arm the gate selects.

## Owner actions

**Before merge**

- Decide the search budget from the three-arm sweep.

**After merge**

- Run Model regression on `main` with `check=record`, `target=discovery_planner`. Download the recording artifact and commit its contents as `server/tests/fixtures/recordings/discovery_planner/` in a follow-up pull request. Skip this if the recording was made locally and is already committed.

**At deploy**

- If the search or inspection defaults changed, spend per search changes with them. Check that the OpenAI and Exa daily call limits cover the new budget. The rollback is restoring the previous defaults.
- A refused or invalid planner reply now yields an empty step. Check the run steps of the first searches for recorded reasons.

## Stop and report if

- `discovery_run` cannot execute against a disposable database without changing production code beyond a connection setting.
- The sweep reaches its spending cap before the third arm finishes. Report the completed arms.
