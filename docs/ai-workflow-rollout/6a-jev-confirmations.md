# 6a. Jev for confirmations

| | |
|---|---|
| Pull request title | Starts with `6a - ` |
| Batch | 6, prompted with 6b, 6c, and 6d |
| Starts after | Batch 5 is merged |
| Class | Behavior-changing experiment. It merges only if the gate adopts it. |
| Paid runs | Paired runs, capped at \$2 |
| Needs the owner | The gate decision |

## Goal

Test whether Jev can answer the pay, preference, requirement, qualification, and remote-option confirmations in place of a Luna call each. The first four checks confirm a conflict. The remote-option check confirms whether a grounded passage establishes an option to work fully remotely.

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
   - Remote option: the quote that claims a fully remote option. Use the same eligibility and grounding checks for the initial assessment and the research follow-up.

   Build both engines' evidence from one function per confirmation, so they cannot drift. Confirm at or above `jev.EVIDENCE_CONFIDENCE_CUTOFF`.
3. The failure class of each confirmation does not change.

## Measure

Run `screening_confirm` on the challenge set and on the development cases, then the composed `screening` target on the panel, each paired with a shared `--cache`. Report unsupported exclusions that newly pass, real restrictions newly lost, cost per confirmation, and latency. Cover a required office day and a genuine fully remote option, including a quote found through research.

## Adopt when

No unsupported exclusion newly passes on the contrast pairs, and cost per confirmation falls by 30% or more.

## Leave alone

- The rule texts, the order of confirmations, and the evidence each one receives. Trimming the description to selected passages for Jev is a separate experiment.
- The early-exclusion cutoff's value.

## Owner actions

**Before merge**

- Give the agent the evaluation keys this experiment needs: OpenAI and AI Gateway. Without them it cannot run the paired scorecard and stops.
- Before the candidate run, record the gain the candidate must deliver and its p95 ceiling.
- Decide from the scorecard: adopt, or keep the default.

**After merge**

- None when the agent recorded the panels locally. For each recording that is missing, run Model regression on `main` with `check=record`, `target=screening` for the panel, and again with `dataset=tests/fixtures/screening_challenge.json` under a `screening_challenge_confirmation` name, and commit the downloaded artifact in a follow-up pull request:
  - `overrides=graph.CONFIRMATION_ENGINE=jev`, committed as `server/tests/fixtures/recordings/screening_confirmation_jev/`.
  - `overrides=graph.CONFIRMATION_ENGINE=luna`, committed as `server/tests/fixtures/recordings/screening_confirmation_luna/`.
  - After an adoption, no `overrides`, committed as `server/tests/fixtures/recordings/screening/`.

**At deploy**

- None while the default is unchanged. If adopted, set `AI_GATEWAY_API_KEY` on the worker and `ROLEWATCH_JEV_DAILY_CALL_LIMIT` on the API and the worker before the deploy. The rollback is reverting the default of `CONFIRMATION_ENGINE`.

## Stop and report if

- Jev's answer for a contrast pair flips between repeats. Report the pair and the probabilities.
- A confirmation's evidence does not fit Jev's context window. Report which one and its size.
- The step's baseline scorecard is older than the last change to that step. Rerun the baseline first.
