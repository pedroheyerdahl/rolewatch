# idx-4c. Shared enrichment

| | |
|---|---|
| Pull request title | Starts with `idx-4c - ` |
| Batch | idx-4, prompted after idx-4a and idx-4b merge. Wave E, alone. |
| Starts after | idx-3 is merged, and AI workflow rollout batches 6 and 7 are merged |
| Class | Behavior-changing |
| Paid runs | Paired screening runs, capped at \$8 |
| Needs the owner | The gate decision |

## Goal

Read the facts of a posting that need a model once, for every workspace, instead of once per workspace that screens it: where an applicant can work from, mandatory languages, seniority, and pay stated in prose. Extract them the first time any workspace screens the opening and reuse them after that. Cost then follows what users look at, not the size of the index.

## Read first

- The screening graph in `server/rolewatch/graph.py` after AI workflow rollout 4a. Policy runs apart from the model calls, and each node is a benchmark target. Build enrichment as one of those nodes.
- `screening_facts.py`, `posting_sources` in `graph.py`, and [the standard posting](../AI_WORKFLOWS.md#32-the-standard-posting).
- [Evidence decides exclusions](../AI_WORKFLOWS.md#23-evidence-decides-exclusions) and the screening section of [the impact gate](../AI_WORKFLOWS.md#76-impact-gate).

## Build

1. **Step `posting_facts`.** A typed input of the posting alone, with no profile or brief, and a typed output of facts, each with its quoted passage. Grounding in code checks every quote against the posting. Listed in `ai_steps`.
2. **Cache.** `rolewatch_index.opening_facts`, keyed by opening and posting version digest, written through `index_store.py`. Global work, charged to the index workspace.
3. **Use in screening.** The screening node reads cached facts when present and calls `posting_facts` when absent. The workspace's own assessment still applies the profile and brief to those facts. Facts are evidence only; a fact never excludes an opening without the same checks screening applies today.
4. **Versioning.** Adding facts to screening input changes the assessment version. State how many saved assessments re-version and what re-screening them costs, and gate re-screening behind the existing recheck allowance.

## Leave alone

- Title triage, and screening's policy and confirmation rules.

## Done when

- A database test shows two workspaces screening one opening make one `posting_facts` call.
- A test shows a fact whose quote is not in the posting is dropped.
- The screening panels replay in CI on the new route.
- The unit, database, and browser suites pass.

## Impact evidence

A paired screening scorecard against `main` on a new sample built with the screening sample builder, never the sample block 5 of the AI workflow rollout used, plus the challenge set. Run it on every selectable screening route, judged by the screening gate on each: false drops, lost recommendations and warranted questions, all-in cost per screened opening at today's workspace count and at ten times that, and p95.

## Owner actions

**Before merge**

- Record the gain the change must deliver and its p95 ceiling before the candidate run.
- Give the agent an OpenAI evaluation key.
- Decide from the scorecard.

**After merge**

- Re-record the screening panel for every selectable engine, as the pull request lists.

**At deploy**

- Run the migration. Saved assessments re-version as stated in the pull request, and re-screening follows the recheck allowance. The rollback is the engine constant that skips the cache.

## Stop and report if

- The paired run newly loses a warranted recommendation or profile question on any selectable route.
