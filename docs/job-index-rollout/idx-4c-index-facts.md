# idx-4c. Facts on the index

| | |
|---|---|
| Pull request title | Starts with `idx-4c - ` |
| Batch | idx-4. Can be developed beside idx-3a and idx-4b. |
| Starts after | AI workflow rollout 6a and 6c. Merge idx-4a's shared daily budget before landing idx-4c. |
| Class | Neutral for users. Facts are saved for the index. Nothing in runs reads them until idx-5. |
| Paid runs | Location read at index, capped by the daily budget |
| Needs the owner | Set the daily budget |

## Goal

Know, for every open opening, the facts `check` needs to rule it out: each work option's mode and hiring area. Board fields state them for some postings. For the rest, run the AI workflow rollout's description fact extraction once per posting version, at index time, and save the result where screening reads it too. Every workspace then filters on known facts, and a candidate that reaches screening already has its description read. [Matching design](matching-design.md#stages-and-their-contracts)

## Read first

- [Matching design](matching-design.md) and [posting facts](../AI_WORKFLOWS.md#32-posting-facts).
- `board_facts` in `server/rolewatch/boards/`, `merge` in `server/rolewatch/posting_facts.py`, and `check` in `server/rolewatch/eligibility.py`, whose `needs` names the facts that could still resolve a setting.
- `extract` in `server/rolewatch/description_facts.py` and the saved-facts table and functions 6c adds.
- `index_store.py` and the crawl loop in `index_crawl.py`.

## Build

1. **Which versions.** Each hourly selection computes board facts from the current posting version of every open opening without a current read. The version needs description facts when board facts leave a work option's mode or hiring area undetermined: it has no `work_options` claim, it has a remote or hybrid option with no `hiring_area`, or the board states a mode or hiring area that a description can contradict, because boards tag narrowly (the December 8 audit found 14 of 414 board-mode exclusions where the description offered a mode the user allowed). That covers an onsite tag next to a description offering remote, and a remote option tagged for one country or region next to a description that allows more. Every board-stated mode or hiring area counts, so a board tag alone is never a final exclusion until the description is read. These versions are queued after the undetermined ones under the same budget. Board facts mark an unpublished field `unstated`, not `unread`, so the test reads claims and never state. Application requirements are read at screening and are not part of this test. The backlog and coverage report both use `needs_description_facts(facts)` in `index_store.py` to identify missing work options.
2. **Extraction.** Submit the 6c work-options group to OpenAI Batch with Luna at medium effort on an hourly schedule, independent of crawls. Keep its prompt, schema and grounding in `description_facts.py`. Ground the quoted zone names in code. Batch collection saves only location facts under the content and location-step digests. Screening loads those facts or runs the same location read synchronously if they are pending or absent. It saves the remaining description facts under a separate step digest.
3. **Budget.** The hosted worker requires `INDEX_FACTS_DAILY_USD` at startup. Use idx-4a's daily budget ledger with the `index_facts` budget for the index workspace. Reserve the worst-case cost on the submission day, then settle it when the batch returns. Pending results remain unread. Within each priority group, work goes newest version first. A version past the budget is retried at the first hourly selection with budget room, usually after the UTC day changes, and until then, its facts stay `unread` with cause `deferred`, which `check` keeps.
4. **Backlog and re-reads.** A command in `index_crawl.py` runs the same path over open openings for which the predicate holds and no result is saved under the current step digest, under the same budget, and prints the count and estimated cost before submitting. The worker collects results on a later pass. A change to the location step digest makes every such opening due again, so a result saved under an old digest never counts as read. The hourly selection queues them newest first under the same budget.
5. **Coverage report.** Add the day's extraction spend and two coverage measures to the latest completed crawl's summary. A selection refreshes it when a new crawl lacks it, when a batch settles, and whenever it scans for reads, which needs budget room. `facts-backlog` refreshes it on demand. Report the share of open postings awaiting a current description read and the share of read postings whose descriptions leave work mode or hiring area unknown. Report both shares overall and by source kind. Silent descriptions count as read, and unknown facts keep the opening visible.

## Leave alone

- `check`, application facts, and the non-location extraction rules.

## Done when

- A database test with board payloads shows that a missing workplace field or a remote option without a hiring area gets priority over complete board tags. An opening with complete board tags still gets read when budget remains.
- A database test shows a version tagged onsite by its board with a description offering remote, and a remote version tagged US-only with a description that also allows Brazil, are each flagged, and that `check` run on its board facts alone before the description is read leaves it `unread`, not excluded.
- A database test shows a changed step digest makes a saved version due again.
- The pull request reports 6c's scorecard on the title plus only the sentences around location, work mode, and hiring terms against the full description, and keeps the shorter input only if no fact is lost.
- A database test shows two versions with the same content digest make one call.
- A test shows the crawl stops extracting at the budget and leaves the rest `unread` with cause `deferred`.
- The unit and database suites pass.

## Impact evidence

On the restored index, report the share of open postings awaiting a current description read, by source kind, before and after the backlog run. Also report extraction cost per version and the backlog's total cost. The read coverage gate is under 5% unread within the budget. Unresolved facts remain visible and are tracked separately.

## Owner actions

**At deploy**

- Set `INDEX_FACTS_DAILY_USD` on the worker before deploying it. The proposal is \$15 a day until idx-7 sets the budget. Set it to 0 to keep paid description reads off.
- Check that `ROLEWATCH_OPENAI_DAILY_CALL_LIMIT` leaves room for the index and every workspace's screening. Set the worker key's Files and Batches permissions and confirm provider capacity. [Benchmark results](results/idx-4c.md#reader-benchmark)
- Run the backlog command once. The pull request gives the command and its estimated cost.
- The rollback is setting the budget to 0. Saved location facts stay valid until the location step digest changes, because they describe the posting only.

## Reader benchmark stop conditions

Apply these stop conditions when evaluating the location read for the backlog.

- 6c's scorecard shows a cost per version at which the daily new versions alone exceed the proposed budget. Report the figure and the share of versions that need extraction.
- On a sample of 100 extracted versions checked by hand, more than 2 state a hiring area or mode the description does not support.
- A change to 6c's step would re-read more openings than a week of the budget covers. Report the count and cost.
