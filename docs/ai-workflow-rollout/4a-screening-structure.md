# 4a. Screening structure

| | |
|---|---|
| Pull request title | Starts with `4a - ` |
| Batch | 4, prompted with 4c |
| Starts after | Batch 3 is merged |
| Class | Neutral on the default route. The Jev route changes and is measured. |
| Paid runs | Paired Jev-route run, capped at \$2 |

## Goal

Separate the screening policy from the model calls, give both engines the same confirmation step and the same rule wording, and save every issue. After this block each screening node is a benchmark target.

## Read first

- `apply_screening_findings` (line 523), `evaluate` with its `confirm` closure (lines 600 to 698), `check_eligibility` (line 732), and `build_graph` (line 783) in `server/rolewatch/graph.py`.
- `assess_posting` in `server/rolewatch/jev.py`, which passes `confirm=None` and has its own location confirmation.
- `record_assessment_result` in `server/rolewatch/screening_runs.py` (lines 391 to 410), which saves three issue kinds.
- [Posting screening](../AI_WORKFLOWS.md#55-posting-screening), [conventions](../AI_WORKFLOWS.md#4-conventions-every-step-follows), and findings 2, 3, and 5 in [review.md](review.md).
- [Batch 3 screening scorecards](results/batch-3-follow-up.md). Use the development and challenge cases for 4a. Leave the private `screening-sample` sealed until Batch 5 pins both arms.

## Build

1. **Policy without model calls.** Split `apply_screening_findings` in two. The first function returns the exclusions the findings propose, in today's order, each marked with the confirmation it needs or none. The second, `decide`, takes the findings and the confirmation answers and returns the card. Neither receives a callback or calls a model.
2. **A `confirm` node.** It asks the confirmations in the order the first function listed them and stops where today's code stops, so the Luna route sends the same requests in the same order as before. The graph becomes `gate`, `early_exclusion`, `assess`, `confirm`, `research`, `decide`. Split `evaluate` so that `assess` builds the payload, calls the model, and grounds the reply. Move the initial remote-option confirmation out of today’s `assess` into `confirm`. Keep its current eligibility checks, short circuits, and position after the conflict confirmations. When research proposes another remote option, use the same confirmation function before grounding the final decision. Preserve the current research failure behavior.
3. **Both engines confirm.** Exclusions proposed by `early_exclusion` go through the same `confirm` node. Move Jev's location confirmation out of `jev.assess_posting` into it. A Jev pay exclusion is no longer applied unconfirmed, and a qualification conflict becomes reachable for Jev.
4. **One rules table.** Put each criterion's rule text in one mapping next to `REQUIREMENT_RULES` in `graph.py`. Build the Luna prompts from it so that every prompt string is byte-identical to today's. Build the Jev questions from the same entries, and delete the separate wording in `jev.py` for role level, local payroll, missing skill, required duty, pay, employer headquarters, and primary work. Where Jev needs a question form, wrap the shared rule text in a short template. List the table and those templates in the `early_exclusion` entry of `ai_steps`. Until this block, most of Jev's question text is inline in `assess_posting` and outside the step digest, so a wording change there does not fail the digest test.
5. **Failure classes and issues.** Apply [convention 8](../AI_WORKFLOWS.md#4-conventions-every-step-follows): a failed primary call or mandatory-requirement confirmation retries or defers the assessment, and a failed pay confirmation, research request, or follow-up keeps the result. Save every issue kind in `record_assessment_result`, including `model_refusal`, `pay_confirmation_deferred`, `pay_confirmation_unavailable`, `eligibility_followup_deferred`, `eligibility_followup_unavailable`, and `early_exclusion_unavailable`, and show them wherever run issues appear today.
6. **Node targets.** Add `screening_early_exclusion`, `screening_assessment`, `screening_confirm`, and `screening_research` under `evals/targets/`. Each runs one node function on a saved state and scores it as the table in [posting screening](../AI_WORKFLOWS.md#55-posting-screening) describes. `screening_confirm` uses the challenge set from block 3b.

## Leave alone

- Prompt text for every Luna step. The digests for `screening_assessment`, the five confirmations, and `eligibility_followup` must not change.
- Confirmation order and short-circuiting. Running them in parallel would add calls.
- Cutoffs, passage selection, and research budgets.
- The default route.
- The location policy in `eligibility_result` and `applicant_country_conflict`, including which evidence wins when the description, structured applicant countries, and the advertised label disagree. In `research`, keep the exit that decides from structured facts on a research source before the follow-up call.

The current implementation in PR #312 routes supplementary research evidence through the follow-up call. The instruction to preserve a structured-fact exit applies where that exit exists. Adding one would change screening behavior.

## Done when

- `rg -n "confirm=" server/rolewatch` returns nothing.
- `rg -n "invoke_screening|invoke_openai|jev\.evaluate" server/rolewatch/graph.py` shows no call inside the two policy functions.
- A database test shows each newly saved issue kind on the run.
- The unit and database suites pass.

## Impact evidence

1. **Default route.** The CI replay of the panel and challenge recordings reports zero changed cases and no `needs_recording`, and the Luna step digests are unchanged. A missing recording means a request changed and the refactor is not neutral.
2. **Jev route.** A paired scorecard, `main` against this branch, with `ROLEWATCH_SCREENING_ENGINE=jev` on the panel and the challenge set with a shared cache. Report exclusions that confirmation removed, exclusions it kept, extra calls per posting, and cost. This informs block 5 and does not block the merge.

## Owner actions

**Before merge**

- None.

**After merge**

- Run Model regression on `main` with `check=record`, `target=screening`, `engine=jev`. Download the recording artifact and commit its contents as `server/tests/fixtures/recordings/screening_jev/` in a follow-up pull request. This block changes the Jev route's requests, so its recording is made again.
- If `recordings/screening_challenge/` has a Jev variant, record it again the same way with `dataset=tests/fixtures/screening_challenge.json`.
- The Luna recordings need no run. They must replay unchanged.

**At deploy**

- State whether saving the new issue kinds needs a migration, with its command.
- Hosted stays on Luna. Runs show every saved issue kind.

## Stop and report if

- A Luna prompt cannot be rebuilt from the rules table with identical bytes. Keep that prompt as it is and report which rule could not be shared.
- The Luna replay changes any case.
