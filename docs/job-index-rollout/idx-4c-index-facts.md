# idx-4c. Facts on the index

| | |
|---|---|
| Pull request title | Starts with `idx-4c - ` |
| Batch | idx-4. Runs beside idx-3a, idx-4a, and idx-4b. |
| Starts after | AI workflow rollout 6a and 6c are merged (both are). Nothing in idx-3 is needed. |
| Class | Neutral for users. Facts are saved for the index. Nothing in runs reads them until idx-5. |
| Paid runs | Extraction on a sample, capped at \$5, then the daily budget in production |
| Needs the owner | Set the daily budget |

## Goal

Know, for every open opening, the facts `check` needs to rule it out: each work option's mode and hiring area. Board fields state them for some postings. For the rest, run the AI workflow rollout's description fact extraction once per posting version, at index time, and save the result where screening reads it too. Every workspace then filters on known facts, and a candidate that reaches screening already has its description read. [Matching design](matching-design.md#stages-and-their-contracts)

## Read first

- [Matching design](matching-design.md) and [posting facts](../AI_WORKFLOWS.md#32-posting-facts).
- `board_facts` in `server/rolewatch/boards/`, `merge` in `server/rolewatch/posting_facts.py`, and `check` in `server/rolewatch/eligibility.py`, whose `needs` names the facts that could still resolve a setting.
- `extract` in `server/rolewatch/description_facts.py` and the saved-facts table and functions 6c adds.
- `index_store.py` and the crawl loop in `index_crawl.py`.

## Build

1. **Which versions.** After the crawl saves a new posting version, compute its board facts. The version needs description facts when board facts leave a work option's mode or hiring area undetermined: it has no `work_options` claim, it has a remote or hybrid option with no `hiring_area`, or the board states a mode or hiring area that a description can contradict, because boards tag narrowly (the December 8 audit found 14 of 414 board-mode exclusions where the description offered a mode the user allowed). That covers an onsite tag next to a description offering remote, and a remote option tagged for one country or region next to a description that allows more. Every board-stated mode or hiring area counts, so a board tag alone is never a final exclusion until the description is read. These versions are queued after the undetermined ones under the same budget. Board facts mark an unpublished field `unstated`, not `unread`, so the test reads claims and never state. Application requirements are read at screening and are not part of this test. One function in `index_store.py`, `needs_description_facts(facts)`, holds the predicate, and the backlog command, the coverage report, and the 5% gate all call it.
2. **Extraction.** Call 6c's `extract` through its saved-facts read, so a version whose content digest was already read is never read again, and save the result with 6c's write function. Use 6c's step, prompt, model, and grouping as they are. Global work binds the index workspace.
3. **Budget.** `INDEX_FACTS_DAILY_USD`, read from the environment with no default in hosted mode, It counts only this step's spend: the day's usage of the `description_facts` step on the index workspace's ledger, plus a hold for calls in flight. Discovery and dedup spend on the same OpenAI row therefore never starves it, and concurrent workers cannot overshoot it. Add a per-step sum to the ledger read if it lacks one. Work goes newest version first. A version past the budget is retried on the next crawl and, until then, its facts stay `unread` with cause `deferred`, which `check` keeps.
4. **Backlog and re-reads.** A command in `index_crawl.py` runs the same path over open openings for which the predicate holds and no result is saved under the current step digest, under the same budget, and prints the count and estimated cost before it starts. A change to 6c's step digest (prompt, model, engine, or grouping) makes every such opening due again, so a result saved under an old digest never counts as read. The crawl requeues them newest first under the same budget.
5. **Coverage report.** Extend the crawl's stored summary with the share of open openings for which the predicate still holds after board and saved facts, by source kind, and the day's extraction spend.

## Leave alone

- 6c's step, prompt, and storage, and `check`. A wrong fact that traces to them is reported, not fixed here.
- Application facts. The form is read at screening, as block 7 decides. The matching design names when that would move.
- Runs and screening.

## Done when

- A database test on real payloads of Greenhouse, Lever, and Ashby shows a version whose board facts state a mode and a hiring area makes no extraction call, a version with no workplace field makes one, and a remote version with no hiring area makes one.
- A database test shows a version tagged onsite by its board with a description offering remote, and a remote version tagged US-only with a description that also allows Brazil, are each flagged, and that `check` run on its board facts alone before the description is read leaves it `unread`, not excluded.
- A database test shows a changed step digest makes a saved version due again.
- The pull request reports 6c's scorecard on the title plus only the sentences around location, work mode, and hiring terms against the full description, and keeps the shorter input only if no fact is lost.
- A database test shows two versions with the same content digest make one call.
- A test shows the crawl stops extracting at the budget and leaves the rest `unread` with cause `deferred`.
- The unit and database suites pass.

## Impact evidence

On the restored index: the share of open openings the predicate flags before and after the backlog run, by source kind, extraction cost per version, and the backlog's total cost. The gate from the matching design is under 5% flagged within the budget.

## Owner actions

**Before merge**

- Set `INDEX_FACTS_DAILY_USD`. The proposal is \$5 a day, to be replaced by idx-7's numbers.
- Give the agent the OpenAI evaluation key.

**After merge**

- None.

**At deploy**

- Set `INDEX_FACTS_DAILY_USD` on the worker.
- Check that `ROLEWATCH_OPENAI_DAILY_CALL_LIMIT` covers the calls the budget allows. At 6c's cost per posting, \$5 is about 20,000 calls a day on top of the backlog, and index calls share the total with every workspace's screening. Raise it first.
- Run the backlog command once. The pull request gives the command and its estimated cost.
- The rollback is setting the budget to 0. Saved facts stay valid until 6c's step digest changes, because they describe the posting only.

## Stop and report if

- 6c's scorecard shows a cost per version at which the daily new versions alone exceed the proposed budget. Report the figure and the share of versions that need extraction.
- On a sample of 100 extracted versions checked by hand, more than 2 state a hiring area or mode the description does not support.
- A change to 6c's step would re-read more openings than a week of the budget covers. Report the count and cost.
