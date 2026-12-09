# idx-5 validation

Shadow uses rank and eligibility checks. The recall gate counts applications,
active restores, and explicit labels attached to open index postings. Title
triage, screening yield, and screening cost are measured during idx-6.

## Strong-label backtest

The local restore held 79,836 open postings. The backtest made zero provider
calls and evaluated the current eligibility rules against the board evidence
and any saved reads on that restore.

| Cohort | Strong positives checked | Positive fact drops | Dismissed openings dropped by `check` |
|---|---:|---:|---:|
| Workspace decisions across four workspaces | 81 | 0 | 25 of 301 |
| Owner's private decisions panel | 77 | 0 | 25 of 299 |

The owner's panel supplied 514 applied or dismissed cases. Its mapped openings
are a separate comparison and do not add to the workspace sample. The 81 strong
positives fall short of 200 across five workspaces.

The restore had no genuine posting embeddings. The backtest therefore leaves
recall at 1,000, 2,000, and 5,000 and rank-plus-check dismissal exclusions
unmeasured. The dismissal counts above cover eligibility checks alone. Missing
description facts stay unread, which limits what eligibility can conclude.

## Restored worker rehearsal

A separate copy with synthetic embeddings exercised the search and worker
entry points. Shadow checked 5,000 eligible openings, kept discovery's inbox
result, and wrote no workspace assessments. The live path completed 32
index-only assessments. A second workspace could read neither the first
workspace's jobs nor its audit records.

Earlier restored timing runs put p95 below the 10-second ceiling for cuts of
1,000, 2,000, and 5,000 using synthetic vectors. These runs measure the
execution path and latency.
