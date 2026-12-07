# 4b. Jev lead ranking for preferred employers

| | |
|---|---|
| Batch | 4, prompted with 4a, 4c, and 4d |
| Starts after | Batch 3 is merged |
| Class | Behavior-changing experiment. It merges only if the gate adopts it. |
| Paid runs | Paired runs, capped at \$2 |
| Needs the owner | The gate decision |

## Goal

Test whether Jev can replace the Luna call that picks which search results for a preferred employer go to the page reader. The task is ranking about 25 short items against the brief.

## Read first

- `search_companies` in `server/rolewatch/preferred.py` and the `preferred_selection` target from block 3e.
- `title_choices` in `server/rolewatch/jev.py` for the request shape.
- [Experiment procedure](README.md#experiment-procedure) and the [impact gate](../AI_WORKFLOWS.md#76-impact-gate).

## Build

1. Add `SELECTION_ENGINE = "luna"` in `preferred.py` and list it in `ai_steps`.
2. When it is `jev`, send one Jev request with the brief and the results, one yes-or-no question per result asking whether it could be an opening at this employer doing the target work. Pass the results with the highest probability, up to the shortlist size, in place of the Luna selection.
3. A Jev failure falls back to the Luna call and records the reason on the company's run step.

## Measure

Run `preferred_selection` on `data/evals/preferred-selection/` twice with a shared `--cache`: the baseline, then `--set preferred.SELECTION_ENGINE=jev` with `--baseline`. Report verified openings left out, results passed on that are not openings, results passed on whose reference is unknown, cost per company, and latency. Block 3e verified every result in each pool, so a result only Jev selects still has a reference.

## Adopt when

No verifiable opening is newly left out, and cost per company falls.

## Leave alone

- The Exa search and its query.
- The shortlist size and the inspections per company.

## Stop and report if

- Fewer than 15 company cases exist. Build more with block 3e's builder first.
- The step's baseline scorecard is older than the last change to that step. Rerun the baseline first.
