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

On December 9 the production location read cost about \$0.00013 a job on Batch, but its prompt has grown to about 2,000 input tokens, most of them uncached. Each read also reserves its worst case, about \$0.00116, so a \$15 daily budget admits about 13,000 reads at a time even though it would pay for over 100,000. At the target scale of 100,000 new jobs a day, reservation throughput, not spend, sets how fast the index is read. [idx-4c results](results/idx-4c.md)

## Read first

- [idx-4c](idx-4c-index-facts.md) and [its results](results/idx-4c.md), the location step in `server/rolewatch/description_facts.py`, and the Batch submit and settle path in `index_crawl.py`.
- The rerunnable normalization benchmark and its labels. [Development](../DEVELOPMENT.md)

## Build

1. **Baseline.** Rerun the benchmark on today's production location step. Report missed and unsupported modes, hiring areas, and time-zone ranges, input tokens split into cached and uncached, output tokens split into reasoning and other, and cost per read on Batch.
2. **Arms.** Measure each lever on its own, then the best combination:
   - A prompt laid out so the fixed instructions form a cacheable prefix of at least the provider's cache minimum, with the posting last.
   - A smaller model tier from the same provider, at the effort levels it offers.
   - An output cap set from the measured reply lengths.
3. **Reservation.** Reserve close to the expected cost of a read, from measured reply lengths with a margin, and settle each batch to its real cost. The daily budget still bounds real spend, and a batch that would exceed it waits.
4. **Adopt** the cheapest arm that loses no labeled fact against the baseline across three repeats, through the [impact gate](../AI_WORKFLOWS.md#76-impact-gate). A changed location step digest makes every opening due again, so report the count and cost of that re-read before deploy.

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
