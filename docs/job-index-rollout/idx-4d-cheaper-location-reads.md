# idx-4d. Cheaper location reads

| | |
|---|---|
| Pull request title | Starts with `idx-4d - ` |
| Batch | idx-4. Runs beside idx-4e and idx-4f. |
| Starts after | idx-4c is merged (it is). |
| Class | Neutral for users when no fact is lost |
| Paid runs | Benchmark arms on the normalization benchmark, capped at \$10 |
| Needs the owner | The gate decision, and approval of any new recurring spend |

## Goal

Read every job's location facts once at index time for \$0.0001 or less per job, with no lost work mode, hiring area, or time-zone fact. Every open opening is still read. Cost falls per read, never by reading fewer jobs.

## Why now

On December 9 the production location read, with its prompt grown to about 2,000 input tokens, cost about \$0.000175 a job on Batch with a cold cache, which is the production case, and about \$0.000057 with a warm one. At the cold rate a \$15 day pays for about 86,000 reads, short of the 100,000-a-day target, so spend binds. Each read also reserves about \$0.00116, so a \$15 budget admits only about 13,000 reads at a time; batches chain as each settles, so the hold slows the day's reads even when spend has room. Both limits need to move. [idx-4c results](results/idx-4c.md)

## Read first

- [idx-4c](idx-4c-index-facts.md) and [its results](results/idx-4c.md), the location step in `server/rolewatch/description_facts.py`, and the Batch submit and settle path in `index_crawl.py`.
- The rerunnable normalization benchmark and its labels. [Development](../DEVELOPMENT.md)

## Build

1. **Baseline.** Rerun the benchmark on today's production location step. Report missed and unsupported modes, hiring areas, and time-zone ranges, input tokens split into cached and uncached, output tokens split into reasoning and other, and cost per read on Batch.
2. **Arms.** Measure each lever on its own, then the best combination:
   - A prompt laid out so the fixed instructions form a cacheable prefix of at least the provider's cache minimum, with the posting last.
   - A smaller model tier from the same provider, at the effort levels it offers.
   - An output cap set from the measured reply lengths.
3. **Reservation.** Real spend never passes the daily budget, so each read's hold stays a proven upper bound on its cost: its counted input tokens at the highest input rate that can apply, plus the enforced output cap at the output rate. Today's hold counts every serialized byte as a token, which makes it about 9 times the real cost. A batch is admitted only when the sum of its holds fits the room left, and its unused hold is released when it settles.
4. **Adopt** the cheapest arm that, against the baseline across three repeats, loses no labeled fact and adds no unsupported work mode, hiring area, or time-zone range, through the [impact gate](../AI_WORKFLOWS.md#76-impact-gate). A changed location step digest makes every opening due again, so report the count and cost of that re-read before deploy.

## Leave alone

- Which jobs are read, `check`, and the non-location description facts read at screening.

## Owner actions

**Before merge**

- Approve the adopted arm from the scorecard, and the re-read cost.

**At deploy**

- Keep `INDEX_FACTS_DAILY_USD` as set unless the owner changes it. The rollback is the previous engine constants.

## Stop and report if

- No arm reaches the target without losing a labeled fact. Report the cheapest arm that loses none.
- An arm needs a new provider or a new recurring charge. Ask the owner first.
