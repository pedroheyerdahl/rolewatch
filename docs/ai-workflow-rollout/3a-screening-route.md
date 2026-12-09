# 3a. Screening route

> The decisions set supersedes this block's original screening gate.

| | |
|---|---|
| Pull request title | Starts with `3a - ` |
| Batch | 3, prompted with 3b to 3f |
| Starts after | Batch 2 is merged |
| Class | Neutral on the default route. The Jev route is opt-in and measured. |
| Paid runs | Paired panel run and the 24 reviewed postings, capped at \$2 |
| Needs the owner | Merge, then close the pull request from `screening-eval-iteration` |

## Goal

The worker and the benchmark invoke one graph that contains the optional Jev early-exclusion node. The default route stays Luna alone and behaves exactly as it does on `main`. This replaces the `screening-eval-iteration` branch.

## Read first

- The branch `screening-eval-iteration` at `1a32c73`: `process_assessment` in `worker.py` (lines 327 to 351), `screening_policy` in `store.py` (line 950), `screening_engine` in `config.py` (line 40), and `assess_posting` in `jev.py`. Read it with `git diff f7bda96 1a32c73`. It is a source to port from. It does not rebase: it conflicts with `main` in eleven files, among them `graph.py`, `jev.py`, `worker.py`, and `screening_runs.py`.
- `assess` and `process_assessment` in `server/rolewatch/worker.py` on `main`. An assessment is claimed with a lease, and every write and provider reservation checks the claim.
- `build_graph` in `server/rolewatch/graph.py` on `main` (line 783).
- `record_assessment_result` and `record_assessment_failure` in `server/rolewatch/screening_runs.py`.
- [Posting screening](../AI_WORKFLOWS.md#55-posting-screening) and findings 1 and 7 in [review.md](review.md).

## Build

1. **Port the Jev route from the branch onto `main`.** Start a new branch from `main` and carry these parts, adapting each to the current code:
   - `config.py`: the engine setting, `JEV_MODEL`, `jev_api_key`, `paid_providers`, and the per-provider daily limit check.
   - `jev.py`: the provider ledger reservation and usage, and the changes to `assess_posting`, including its own location confirmation. Keep Jev's local payroll wording inside `jev.py`. The branch shares it with the Luna prompt, and block 4a builds that shared table.
   - `telemetry.py`, `screening_runs.py`, `api.py`, and `web/`: the Jev billing category, pausing and resuming a run on Jev billing, the Jev allowance reasons, and their labels.
   - `.env.example`, `compose.yaml`, `docs/OPERATIONS.md`, and the tests for the parts above.
2. **Name the setting for its workflow.** The branch reads `ROLEWATCH_AI_ENGINE` with values `openai` and `jev`. Rename it to `ROLEWATCH_SCREENING_ENGINE` with values `luna` and `jev`, default `luna`, in `config.py`, `.env.example`, `compose.yaml`, and `docs/OPERATIONS.md`. It selects the posting screening route and nothing else.
3. **Move the route into the graph.** Add an `early_exclusion` node between `gate` and `assess`. It runs when `screening_engine()` returns `jev`, calls `jev.assess_posting`, and ends the route on a grounded exclusion with `screening_model` set. Otherwise it continues to `assess`. `process_assessment` becomes one `graph.invoke` again. `facts_gate` runs once, in `gate`, so remove the call at the top of `jev.assess_posting`.
4. **Take the engine out of the version key.** `screening_policy()` returns `POLICY`. Switching the route re-versions nothing. Each saved result keeps the route and model that produced it. Remove the tests and the paragraph in `docs/OPERATIONS.md` under "Switch screening engines" that describe re-screening after a switch.
5. **Narrow the fallback.** Delete the handler that catches `APIError`, `OSError`, `HTTPException`, and `ValueError` around the Luna stage.
   - A Jev provider error or malformed reply adds the issue `early_exclusion_unavailable` and continues to `assess`.
   - After Jev retains a posting, a Luna provider error propagates to `record_assessment_failure`, as it does on the Luna route.
   - After Jev retains a posting, a daily `PaidUsageLimit` saves the Jev card as the visible result with its issue and requeues the assessment for `retry_at`, so Luna completes it when the allowance resets. A lifetime limit saves the card with its issue and does not requeue.
6. **One screening target.** `evals/targets/screening.py` invokes the graph. The route comes from `ROLEWATCH_SCREENING_ENGINE`, and the report header records it. Delete `targets/screening_jev.py`. In `model-regression.yml`, the `engine` input takes `luna` or `jev` and sets that variable. Keep the workflow's `dataset` and `overrides` inputs and its ability to record any target on either route. The Jev route needs both the OpenAI key and the AI Gateway key. A unit test shows that a recording saved on the Jev route replays on that route with the variable unset and no keys.
7. **Route tests.** In `server/tests/db/test_worker_replay.py`, with replies supplied through the observer, assert the ordered list of provider steps and the saved result for five cases: a structured-fact exclusion (no provider call), a Jev exclusion (`early_exclusion` only), a Jev pass completed by Luna, a pass that reaches research, and a daily limit hit after a Jev pass.

## Leave alone

- The default. Hosted keeps the variable unset.
- `apply_screening_findings` and the confirmation calls. Block 4a restructures them.
- The branch's changes to the Luna route. They alter Luna prompts and policy, so carrying them would change the default route, and the remote-location rule on `main` lives in the same functions. Leave all of these on the branch:
  - `LocationConfirmation` and its prompt in `check_eligibility`.
  - The reordering in `eligibility_result` and the line matching in `work_option_evidence`.
  - The edits to `WORK_OPTIONS_RULES` and `ASSESSMENT_PROMPT`, including `LOCAL_PAYROLL_RULE`.
  - The mixed-currency guard in `screening_facts.py`.
  - The two new panel cases and the changed expectation in `screening_eval.json`.
  - The `model_configured()` condition in `discovery.py`.
- Jev's question wording and cutoffs.

## Done when

- `rg -n "jev\." server/rolewatch/worker.py` shows no call to `jev.assess_posting`.
- The five route tests pass.
- The CI replay of the committed panel recordings passes on the default route.
- `git diff main -- server/rolewatch/screening_facts.py server/tests/fixtures/screening_eval.json` is empty, and no Luna prompt constant in `graph.py` differs from `main`.

## Impact evidence

1. **Default route.** The CI replay reports zero changed cases, and the step digests for Luna steps are unchanged.
2. **Jev route.** A paired scorecard on the synthetic panel with a shared cache:

   ```sh
   cd server
   python -m rolewatch.evals screening --dataset tests/fixtures/screening_eval.json \
     --cache ../data/evals/cache/screening --max-usd 1 --out ../data/evals/3a-luna.json
   ROLEWATCH_SCREENING_ENGINE=jev python -m rolewatch.evals screening \
     --dataset tests/fixtures/screening_eval.json --cache ../data/evals/cache/screening \
     --baseline ../data/evals/3a-luna.json --max-usd 1 --out ../data/evals/3a-jev.json
   ```

   Repeat on `data/evals/screening-reviewed-24/` when it exists. The 24-posting result reported for that branch was measured with the branch's Luna-side changes, so a different result here is expected and is reported as found. Report false drops, missed conflicts, Recommended and profile-question parity, cost per posting, and latency by path. The result informs block 5 and does not block this merge, because the default is unchanged.

3. **Reviewed postings.** List each case the Luna route fails on the 24 reviewed postings by case ID and deciding criterion, without employer names or URLs. For each, say whether a Luna-side change left on the `screening-eval-iteration` branch at `1a32c73` targets it.

## Owner actions

**Before merge**

- None.

**After merge**

- Close the open pull request from `screening-eval-iteration` without merging. Keep the branch, because the Luna-side changes on it may return.
- Run Model regression on `main` with `check=record`, `target=screening`, `engine=jev`. Download the recording artifact and commit its contents as `server/tests/fixtures/recordings/screening_jev/` in a follow-up pull request. Its report is the Jev scorecard for the panel that block 5 reads.
- After block 3b reports, decide which Luna-side changes from that branch to bring back.

**At deploy**

- Leave `ROLEWATCH_SCREENING_ENGINE` unset on the API and the worker. Hosted stays on Luna until block 5.
- Trying the Jev route anywhere needs `ROLEWATCH_SCREENING_ENGINE=jev` on the API and the worker, `AI_GATEWAY_API_KEY` on the worker, and `ROLEWATCH_JEV_DAILY_CALL_LIMIT` on both. The worker refuses to start on the Jev route without the key.
- State whether the change needs a migration. A route switch leaves saved assessment versions alone, so it re-screens nothing.

## Stop and report if

- The assessment state machine cannot hold a saved visible result and a queued retry for the same version. Describe the states and the claim involved. Do not add a new state.
- The Jev route cannot run on `main`'s eligibility functions without one of the changes left on the branch. Name the change and the case that needs it.
