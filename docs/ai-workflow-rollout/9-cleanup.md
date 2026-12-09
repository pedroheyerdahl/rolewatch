# 9. Cleanup

| | |
|---|---|
| Pull request title | Starts with `9 - ` |
| Batch | 9, alone |
| Starts after | 8a, 8b, and 8c have each merged or closed with a recorded result, and so has 8d unless 8b's result dropped it |
| Class | Neutral |
| Paid runs | None |

## Goal

Remove what earlier iterations left behind, now that each remnant's replacement exists, and retire this folder.

## Read first

- Finding 10 in [review.md](review.md).
- [Posting facts](../AI_WORKFLOWS.md#32-posting-facts).

## Build

Block 7 deleted the old screening route. This block removes what is left around it. Each item has a condition. Check it against the hosted database and skip the item when it fails, naming the count that blocked it.

| Remove | Where | Condition |
|---|---|---|
| Reads of `review_question` | The job queries in `api.py`, `REVIEW_RESULT` in `queues.py`, the screening target | No stored assessment result has the key |
| The shadow sample: `ROLEWATCH_JEV_SHADOW`, `JEV_SAMPLE_SIZE`, and `title_triage_sample` | `worker.py` | The `title_triage` target from block 3c builds its cases from the database |
| The comparison commands and their helpers in `jev.py` | `compare_title_triage`, `compare_postings`, and the command-line entry | No engine constant in `ai_steps` can select Jev for title triage |
| `jev.py` itself, its pricing, and its ledger name | `jev.py`, `paid_usage.py`, `config.py` | No step has a Jev engine, because blocks 8b and 8d kept none, and no evaluation target uses Jev, including the judge in `search_suggestions` |
| The pricing row for `gpt-6.1-terra` | `paid_usage.py` and `config.py` | No step's model constant names it, and the fallback reservation in `paid_usage.py` uses the models that steps name |
| The name `SEARCH_MODEL` | `config.py`, `store.py`, `worker.py` | Rename it to say what it is, a salt that keeps saved assessment versions and title decisions valid, and keep its value so nothing re-versions |
| The older-results branch | The result reader in `store.py` | No stored result has the older shape |
| The compatibility check on a saved conflict of kind `avoid_work` | `graph.py`, if block 7 left it | No stored envelope has that kind |

Then:

1. Delete `docs/ai-workflow-rollout/`. Move any measurement that a standing decision still cites into the relevant section of [AI workflows](../AI_WORKFLOWS.md) as one sentence with its sample size.
2. Delete section 8 of AI workflows and the sentence in its opening paragraph that points to it.
3. Read `docs/ARCHITECTURE.md` and `docs/OPERATIONS.md` against the code and correct every sentence about screening, title triage, and evaluation that is no longer true. Leave discovery to [idx-6](../job-index-rollout/idx-6-cutover.md), which rewrites it.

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
