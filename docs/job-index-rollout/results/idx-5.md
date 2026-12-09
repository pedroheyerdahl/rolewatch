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

## Impact evidence still due

The restored database contains 81 exact-identity applied opening pairs across
three workspaces. The required independent cohort is 200 across five.

Run the paid shadow comparison with evaluation keys under the shared $15 cap.
Record the comparison at 1,000, 2,000, and 5,000 on the same cohort. The recall
gates require at least 200 independently labeled positives across five
workspaces. Before changing title triage, confirm that it drops zero positives
and saves more screening spend than it costs.
