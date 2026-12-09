# 8c. Exa Decisions for employer headquarters

| | |
|---|---|
| Pull request title | Starts with `8c - ` |
| Batch | 8 |
| Starts after | Batch 7 is merged. Employer research changed after block 7 (one headquarters search per company), so run a fresh baseline. |
| Class | Behavior-changing experiment. It merges only if the gate adopts it. |
| Paid runs | Paired runs, capped at \$2 |
| Needs the owner | The gate decision |

## Goal

Test whether Exa Decisions can fill the `employer_hq_country` fact as a typed answer inside the research search, in place of the follow-up read for that fact.

## Read first

- `research` and `_research` in `server/rolewatch/employer.py` and the `research_facts` node in `server/rolewatch/graph.py`.
- [Exa Decisions](https://exa.ai/docs/search/decisions) for the request and response fields and current pricing.
- The composed `screening` target, run live on cases where `check` needs `employer_hq_country`.
- [Experiment procedure](README.md#experiment-procedure) and the [impact gate](../AI_WORKFLOWS.md#76-impact-gate).

## Build

1. Add `HEADQUARTERS_SOURCE = "followup"` in `employer.py` and list it in `ai_steps`.
2. When it is `decisions`, add one decision to the employer research search asking for the headquarters country, with an explicit unknown option. Accept an answer only when it cites a source that passes the existing same-brand or official-domain filter. Emit the answer as a claim with source `research`, the cited URL as its `ref`, and the cited text as its quote. Skip the follow-up read when headquarters was the only fact needed.
3. Price the request in `exa_client.post` from the documented rate.

## Measure

Run it live on the development cases whose headquarters fact is unstated, paired. Report resolution rate, wrong confident resolutions against the owner's check of each changed case, cost per resolved question, and latency.

## Adopt when

The resolution rate holds or rises with no wrong confident resolution, and cost per resolved question falls.

## Leave alone

- Research for a work option's hiring area and its follow-up read.
- The source filter.

## Owner actions

**Before merge**

- Give the agent the evaluation keys this experiment needs: OpenAI and Exa. Without them it cannot run the paired scorecard and stops.
- Before the candidate run, record the gain the candidate must deliver and its p95 ceiling.
- Decide from the scorecard: adopt, or keep the default.
- Confirm the Exa plan in use includes Decisions.
- Check each changed case against its sources.

**After merge**

- None. This candidate runs only against live search, so it has no committed panel. A unit test with a stubbed reply covers it.

**At deploy**

- None while the default is unchanged. If adopted, Exa research requests carry a decision. Check Exa spend per search on the first runs. The rollback is reverting the default of `HEADQUARTERS_SOURCE`.

## Stop and report if

- The Exa plan in use does not include Decisions.
- Fewer than 20 development cases have unknown headquarters.
- The step's baseline scorecard is older than the last change to that step. Rerun the baseline first.
