# 6a. Jev for confirmations

| | |
|---|---|
| Batch | 6, prompted with 6b, 6c, and 6d |
| Starts after | Batch 5 is merged |
| Class | Behavior-changing experiment. It merges only if the gate adopts it. |
| Paid runs | Paired runs, capped at \$2 |
| Needs the owner | The gate decision |

## Goal

Test whether Jev can answer the pay, preference, requirement, and qualification confirmations in place of a Luna call each. A confirmation is a yes-or-no judgment on whether a quoted passage establishes a conflict with specific evidence about the candidate.

## Read first

- The `confirm` node in `server/rolewatch/graph.py` and the rules table from block 4a.
- The `screening_confirm` target and the challenge set.
- [Experiment procedure](README.md#experiment-procedure) and the [impact gate](../AI_WORKFLOWS.md#76-impact-gate).

## Build

1. Add `CONFIRMATION_ENGINE = "luna"` in `graph.py` and list it in `ai_steps`.
2. When it is `jev`, ask one yes-or-no question per confirmation. The state carries the same evidence its Luna counterpart receives, since the quote and the rule alone cannot decide a conflict. The same requirement conflicts with one profile and is met by another.
   - Pay: the quote, the upper amount, the period, the pay currency, the residence country, and the description.
   - Preference: the kind, the preference, the quote, and the description.
   - Requirement: the rule, the country, the quote, the description, and the screening context with the saved settings.
   - Qualification: the rule, the quote, the cited profile facts, and the description.

   Build both engines' evidence from one function per confirmation, so they cannot drift. Confirm at or above `jev.EVIDENCE_CONFIDENCE_CUTOFF`.
3. The failure class of each confirmation does not change.

## Measure

Run `screening_confirm` on the challenge set and on the development cases, then the composed `screening` target on the panel, each paired with a shared `--cache`. Report unsupported exclusions that newly pass, real restrictions newly lost, cost per confirmation, and latency.

## Adopt when

No unsupported exclusion newly passes on the contrast pairs, and cost per confirmation falls by 30% or more.

## Leave alone

- The rule texts, the order of confirmations, and the evidence each one receives. Trimming the description to selected passages for Jev is a separate experiment.
- The early-exclusion cutoff's value.

## Stop and report if

- Jev's answer for a contrast pair flips between repeats. Report the pair and the probabilities.
- A confirmation's evidence does not fit Jev's context window. Report which one and its size.
- The step's baseline scorecard is older than the last change to that step. Rerun the baseline first.
