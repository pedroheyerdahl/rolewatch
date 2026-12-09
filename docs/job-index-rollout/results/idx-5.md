# idx-5 validation

The shadow cascade ranks the whole open pool for each full search. It checks
saved facts in rank order and sends the first 1,000 eligible openings to title
triage and the screening funnel. It records results separately from the live
inbox and uses index provider budgets.

## Restored database timing

The database had 79,836 open postings. Each cut ran 12 times across five saved
briefs with two synthetic 512-dimensional brief vectors and synthetic posting
vectors. PostgreSQL ranked the restored postings and the matcher applied the
current eligibility rules. The snapshot had no saved description reads, so
these timings cover an unread backlog. No provider calls were made. The final timing run overlapped with the local
PostgreSQL suite.

| Candidate cut | Match p50 | Match p95 | Fill |
| ---: | ---: | ---: | ---: |
| 1,000 | 1.16 s | 3.27 s | 1,000 on all runs |
| 2,000 | 1.41 s | 2.26 s | 2,000 on all runs |
| 5,000 | 2.08 s | 2.98 s | 5,000 on all runs |

All three cuts fit the 10-second match ceiling in this rehearsal. The default
stays at 1,000 pending measurements with real embeddings, saved location facts,
and screened outcomes from the same cohort. No candidate-cut recall, title
triage savings, or end-to-end yield claim follows from the timing test.

## Worker rehearsal

On a separate restore of the same index, the normal search and assessment
queues processed 32 index-only live results. In shadow mode the worker
screened 32 candidates and wrote only the original discovery result to the
inbox. A different workspace could read none of the first workspace's jobs
or index evidence. The scorecard command read the stored shadow run. Board
and provider replies were stubbed for this rehearsal.

At 1,000 indexed jobs, a slow search-settlement plan scanned the workspace's
assessments for each job. On the same data, looking up each current assessment
by its workspace and version reduced that query from 11.36 seconds to
18 milliseconds in `EXPLAIN ANALYZE`. Across three paired repeat searches
with 1,000 candidates, median worker time was 5.11 seconds before the change
and 4.98 seconds after. Neither arm queued new assessments.

## Impact evidence still due

The restored database contains 81 exact-identity applied opening pairs across
three workspaces. The required independent cohort is 200 across five.

Run the paid shadow comparison with evaluation keys under the shared $15 cap.
Record the comparison at 1,000, 2,000, and 5,000 on the same cohort. The recall
gates require at least 200 independently labeled positives across five
workspaces. Before changing title triage, confirm that it drops zero positives
and saves more screening spend than it costs.

### Review follow-up

After migration 29, the restored index held 79,836 open postings. Six full search
and shadow worker replays checked 5,000 eligible openings apiece while screening
only the configured cut of 32. Match p95 was 4.76 seconds using synthetic embeddings. Each report
retained at most 5,000 raw ranks plus deeper discovery-positive positions.
The live worker completed 32 index-only assessments. Shadow preserved the original
discovery result and wrote no workspace assessments. A second workspace could
read none of the first workspace's results. This run used provider fixtures and
measured the entry points, data isolation, and ranking latency.
