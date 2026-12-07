# 7. Cleanup

| | |
|---|---|
| Pull request title | Starts with `7 - ` |
| Batch | 7, alone |
| Starts after | Batch 6 is merged |
| Class | Neutral |
| Paid runs | None |

## Goal

Remove what earlier iterations left behind, now that each remnant's replacement exists, and retire this folder.

## Read first

- Finding 10 in [review.md](review.md).
- [The standard posting](../AI_WORKFLOWS.md#32-the-standard-posting).

## Build

Each item has a condition. Check it against the hosted database and skip the item when it fails, naming the count that blocked it.

| Remove | Where | Condition |
|---|---|---|
| The archived SmartRecruiters correction in `posting_sources` | `graph.py:390-393` | No stored posting has a `workplace` fact with source `location.remote` and value `onsite`. If some remain, rewrite those facts in a one-off backfill run through `python -m rolewatch.pilot`, then remove the branch. |
| The Ashby and Lever check in `posting_sources`, with its imports of `ats_lead` and `UNPLACED_LOCATION` | `graph.py`, the branch that sets `remote_posting_locations` | The Ashby and Lever adapters emit the remote location list as a fact in `source_facts`, every stored Ashby or Lever posting marked remote carries it, and `posting_sources` sends the model the same `remote_posting_locations` value as before. Backfill stored postings through `python -m rolewatch.pilot` without changing an assessment version. |
| Remote-country label parsing in `applicant_country_conflict` | `graph.py`, including `REMOTE_COUNTRY_LABEL` | Board adapters emit the countries from remote-country labels as `applicant_locations` facts, every stored posting with such a label carries them, and the challenge set replays unchanged. Backfill stored postings as for the Ashby and Lever row. |
| Reads of `review_question` | `api.py:555-556`, `queues.py:37`, the screening target | No stored assessment result has the key |
| The shadow sample: `ROLEWATCH_JEV_SHADOW`, `JEV_SAMPLE_SIZE`, and `title_triage_sample` | `worker.py:43`, `worker.py:72-78` | The `title_triage` target from block 3c builds its cases from the database |
| The comparison commands and their helpers in `jev.py` | `compare_title_triage`, `compare_postings`, and the command-line entry | Block 4c is decided |
| The pricing row for `gpt-6.1-terra` | `paid_usage.py:32` | No step's model constant names it, and the fallback reservation at `paid_usage.py:172-173` uses the models that steps name |
| The name `SEARCH_MODEL` | `config.py:10-11`, `store.py:797`, `worker.py:50` | Rename it to say what it is, a salt that keeps saved assessment versions and title decisions valid, and keep its value so nothing re-versions |
| The older-results branch | `store.py:815-823` | No stored result has the older shape |
| The compatibility check on a saved conflict of kind `avoid_work` | `graph.py:626` | No stored envelope has that kind |

Once the job index exists, stored postings also include `rolewatch_index.posting_versions`. Check every condition above against those rows too, and run each backfill on them through `index_store.py`. A backfill rewrites index versions in place without creating new ones, so it never queues a new version into a workspace or re-versions a workspace assessment.

Then:

1. Delete `docs/ai-workflow-rollout/`. Move any measurement that a standing decision still cites into the relevant section of [AI workflows](../AI_WORKFLOWS.md) as one sentence with its sample size.
2. Delete section 8 of AI workflows and the sentence in its opening paragraph that points to it.
3. Read `docs/ARCHITECTURE.md` and `docs/OPERATIONS.md` against the code and correct every sentence about screening, title triage, and evaluation that is no longer true. Leave discovery to [idx-5](../job-index-rollout/idx-5-cutover.md), which rewrites it.

## Leave alone

- Anything whose condition fails.
- Behavior. No step digest changes.

## Done when

- `rg -n "ROLEWATCH_JEV_SHADOW|review_question|ai-workflow-rollout" .` returns nothing outside Git history, apart from items whose condition failed.
- The step digests are unchanged, and the CI replay reports zero changed cases.
- The unit, database, and browser suites pass.

## Impact evidence

The condition check for each row with its count, and the unchanged replay.

## Owner actions

**Before merge**

- Run each condition check against the hosted database. The pull request gives the query for each row.
- Approve each backfill before it runs.

**After merge**

- None.

**At deploy**

- Run each backfill through `python -m rolewatch.pilot` before deploying the code that removes its branch. The pull request gives the exact commands and their order.
- Remove `ROLEWATCH_JEV_SHADOW` from the worker's environment.
- No saved assessment version or title cache key may change. Stop the deploy if one does.

## Stop and report if

Removing an item changes a saved assessment version or a title cache key.
