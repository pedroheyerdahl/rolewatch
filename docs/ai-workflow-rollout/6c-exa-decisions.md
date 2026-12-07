# 6c. Exa Decisions for employer headquarters

| | |
|---|---|
| Batch | 6, prompted with 6a, 6b, and 6d |
| Starts after | Batch 5 is merged |
| Class | Behavior-changing experiment. It merges only if the gate adopts it. |
| Paid runs | Paired runs, capped at \$2 |
| Needs the owner | The gate decision |

## Goal

Test whether Exa Decisions can return the employer's headquarters country as a typed answer inside the research search, in place of the follow-up read for that question.

## Read first

- `research` and `_research` in `server/rolewatch/employer.py` and the `research` node in `server/rolewatch/graph.py`.
- [Exa Decisions](https://exa.ai/docs/search/decisions) for the request and response fields and current pricing.
- The `screening_research` target.
- [Experiment procedure](README.md#experiment-procedure) and the [impact gate](../AI_WORKFLOWS.md#76-impact-gate).

## Build

1. Add `HEADQUARTERS_SOURCE = "followup"` in `employer.py` and list it in `ai_steps`.
2. When it is `decisions`, add one decision to the employer research search asking for the headquarters country, with an explicit unknown option. Accept an answer only when it cites a source that passes the existing same-brand or official-domain filter. Skip the follow-up read when headquarters was the only open question.
3. Price the request in `exa_client.post` from the documented rate.

## Measure

Run `screening_research` live on the development cases with unknown headquarters, paired. Report resolution rate, wrong confident resolutions against the owner's check of each changed case, cost per resolved question, and latency.

## Adopt when

The resolution rate holds or rises with no wrong confident resolution, and cost per resolved question falls.

## Leave alone

- Work-location research and its follow-up read.
- The source filter.

## Stop and report if

- The Exa plan in use does not include Decisions.
- Fewer than 20 development cases have unknown headquarters.
- The step's baseline scorecard is older than the last change to that step. Rerun the baseline first.
