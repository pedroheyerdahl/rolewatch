# 7. The funnel

| | |
|---|---|
| Pull request title | Starts with `7 - ` |
| Batch | 7, alone |
| Starts after | Batch 6 is merged |
| Class | Behavior-changing. It replaces the screening route. |
| Paid runs | Paired runs on every screening dataset and the sealed sample, capped at \$12 |
| Needs the owner | Adjudicate the disagreements, decide, then deploy with the policy procedure |

## Goal

Make screening the funnel in the spec: fact stages from cheapest to most open-ended, one `check` in code after each, and the fit step last. Delete the route it replaces in the same pull request.

## Read first

- [The funnel](../AI_WORKFLOWS.md#33-the-funnel), [posting screening](../AI_WORKFLOWS.md#55-posting-screening), and the [impact gate](../AI_WORKFLOWS.md#76-impact-gate).
- `check` in `server/rolewatch/eligibility.py`, `board_facts`, `read_form` and `application_facts`, and `extract` in `description_facts.py`.
- `build_graph`, `assess`, `confirm_node`, `research`, and `decide` in `server/rolewatch/graph.py`, and `process_assessment` in `server/rolewatch/worker.py`.
- `research` in `server/rolewatch/employer.py`.
- "Changing the screening policy" in `docs/OPERATIONS.md`.

## Build

1. **Graph.** State holds the posting, the settings, the profile, `facts`, the latest `Check`, and the card. Nodes: `board_facts`, `application_facts`, `description_facts`, `research_facts`, `check`, `fit`, and `publish`.
   - Every fact node merges its claims into `facts` and goes to `check`.
   - `check` goes to `publish` on an exclusion. Otherwise it goes to the next fact node that has not run and can supply a fact in `needs`. When none can, it goes to `fit`.
   - `STAGE_ORDER` names the order of the fact nodes and is listed in `ai_steps`.
   - A fact step other than `research_facts` that raises retries or defers the assessment through the worker's existing attempts, as [convention 8](../AI_WORKFLOWS.md#4-conventions-every-step-follows) says. Only after the last attempt does the fact become `unread` with `read_failed`. A test shows a provider outage publishes no opening. A `research_facts` failure is optional: it records the issue, leaves its facts `unread` with `read_failed`, and keeps the result.
2. **Saved facts.** One table for application and description facts, keyed by the step digest and the digest of what the step read: the questions of the form for application facts, and the posting's content for description facts, with no workspace key, written in a control transaction through `store.py`. The facts describe the posting only, so every workspace and the job index reuse one read. The workspace that misses pays for the call. A fact node reads the table first and calls its step only on a miss. A settings change therefore re-runs `check` and `fit` and no fact step.
3. **Research as facts.** `research_facts` runs only when `needs` names `employer_hq_country` or a work option's hiring area. The existing first-party retrieval stays. Its follow-up model step returns claims with quotes and a source URL, and receives no settings.
4. **Fit.** The assessment step keeps what needs judgment about the user: whether the work is the target work, declined duties, missing skills, required languages the profile contradicts, qualification conflicts, the narrative, and the profile question. Remove everything `check` now decides from its prompt and schema: eligibility, work options, employer country, employment type, work authorization, local payroll, pay, and role level. Keep the confirmation of a fit exclusion against its quoted passage.
5. **Card.** Keep the result fields the API and the web read today, filled from `Check` and the fit result. Add `unknowns`: each unresolved setting with its fact state and cause. Show them under Things to confirm with one sentence per cause.
6. **Delete** in this pull request, with their tests:
   - From `graph.py`: the `Eligibility` models and `WORK_OPTIONS_RULES`, `ELIGIBILITY_RULES`, and `ELIGIBILITY_PROMPT`. `eligibility_result`, `applicant_country_conflict`, `remote_only_arrangement`, `posting_sources`, `confirm_remote_options`, `verify_application_boundary`, `confirm_application_boundaries`, and `confirm_jev_location`. The pay, requirement, remote-option, and application-boundary confirmations. `facts_gate` and `early_exclusion`.
   - `assess_posting` and the screening questions in `jev.py`, `ROLEWATCH_SCREENING_ENGINE`, and `screening_engine`.
   - `structured_source_facts`, `posting_location`, and readers of `source_facts`, once nothing calls them.
   - The node targets `screening_early_exclusion`, `screening_confirm`, `screening_assessment`, and `screening_research`, and the `screening_jev` recording.
7. **Targets.** `screening` invokes the new graph. Add `eligibility_check` over the incident set's expected facts, and `screening_fit`. Record every screening panel again.
8. **Policy version.** Change `POLICY` once.
9. **Re-screen old location exclusions.** A one-time backfill through `python -m rolewatch.pilot` queues every open job whose current assessment was excluded on location: at the `eligibility` stage, or at the `assessment` stage with `location_scope` set to `excluded`. Board facts and `check` run first, so most of them cost no model call. Saved human decisions stay. The owner confirmed this on December 8.
10. **Index shadow.** If idx-3a has merged, its shadow dry run calls the screening graph. Point it at the new graph in this pull request.

## Measure

Run the old route on `main` and the funnel on this branch with a shared `--cache`, then compare:

1. The screening panel, the challenge set, and the incident set. On the incident set, also run three times without `--cache`, so each run gets independent replies.
2. `data/evals/screening-reviewed-24/`.
3. The sealed `data/evals/screening-sample/`. This is its one use. Write a review file with every case whose visibility differs and a seeded tenth of the agreements, for the owner to adjudicate. Rates use the whole sample as the denominator.

Report false drops and missed conflicts by criterion, the share of visible openings with an unknown and the split by cause, the share excluded with no model call, model calls and cost per posting, and latency by stage.

## Adopt when

- Every incident case and its twin is decided correctly, and all three runs agree on every case.
- No challenge case newly fails.
- The [impact gate](../AI_WORKFLOWS.md#76-impact-gate) passes on the adjudicated sample. The gain recorded before the sample runs is fewer missed conflicts per 100 cases, the failure the incident set holds.

## Leave alone

- Title triage, discovery, verification, and the profile workflows.
- The rules in `eligibility.py`. A wrong decision that traces to a rule is reported, and the owner decides.
- The inbox queues and saved human decisions.

## Done when

- `graph.py` holds no function that takes both a model reply and the residence country.
- `rg -n "source_facts|ROLEWATCH_SCREENING_ENGINE|location_scope.*unknown" server/rolewatch` shows only the card field the API reads.
- A database test shows a settings change re-screens a posting with no fact-step call.
- The unit, database, and browser suites pass, and every recording replays.

## Impact evidence

The paired scorecards above, the adjudication counts, and the line count of `graph.py` and `jev.py` before and after.

## Owner actions

**Before merge**

- Give the agent the OpenAI and Exa evaluation keys.
- Record the gate before the sample runs: the adoption rule above, and a p95 ceiling per posting.
- Adjudicate every disagreement in the review file. The result is inconclusive while one is open.
- Decide: adopt, or keep the old route and report what failed.

**After merge**

- None when the panels were recorded locally. Otherwise run Model regression on `main` with `check=record` for `screening`, for `screening` with `dataset=tests/fixtures/screening_challenge.json`, and for `screening` with `dataset=tests/fixtures/posting_facts_eval.json`, and commit each artifact.

**At deploy**

- Run the migration for the saved-facts table. The pull request gives the command.
- The policy version changes. Follow the stop-before-start procedure in `docs/OPERATIONS.md`.
- Remove `ROLEWATCH_SCREENING_ENGINE` from the API and the worker.
- Each full search re-screens up to 100 visible jobs per workspace.
- Run the location re-screen backfill once the new route is live. The pull request gives the command, the job count per workspace, and the estimated cost. The pull request states the estimated cost.
- After the first searches, check the share of visible openings with an unknown, by cause, against the scorecard.
- The rollback is redeploying the previous release with the same procedure.

## Stop and report if

- An incident case fails because a fact stage missed or misread a fact. Name the stage and the fact. Fix the stage only if the fix passes that stage's own target with no other change.
- The old route and the funnel disagree on more than 60 sample cases. Report the pattern by criterion before asking for adjudication.
- A field the API or the web reads cannot be filled from `Check` and the fit result.
