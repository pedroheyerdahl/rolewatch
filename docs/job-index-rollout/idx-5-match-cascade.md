# idx-5. Match cascade in shadow

| | |
|---|---|
| Pull request title | Starts with `idx-5 - ` |
| Batch | idx-5, alone. |
| Starts after | idx-3a and idx-4c are merged. |
| Class | Behavior-changing, shadow only. Discovery still owns live search results. |
| Paid runs | Shadow uses the Search Brief query embedding. The historical backtest replays existing query replies. |
| Needs the owner | Merge |

## Goal

Measure whether the shared index ranks and keeps openings people have explicitly acted on. Apply the same eligibility check live matching uses, and compare cuts of 1,000, 2,000, and 5,000 eligible openings on the same cohort.

## Build

1. **Match.** Rank the open index by the workspace's Search Brief. Merge board and saved facts and apply `check` in ranked pages. Openings with unread or unstated facts stay eligible. An embedding backlog follows the embedded ranking.
2. **Live entry point.** Keep live matching available for idx-6. It excludes openings the workspace already decided, reuses assessment versions, and hands new candidates through the existing title filter and workspace ingestion. `MATCH_CANDIDATES` defaults to 1,000. `INDEX_TITLE_TRIAGE` controls live title triage.
3. **Shadow.** With `INDEX_MATCH_MODE=shadow`, a full search queues an audit after discovery settles. Rank and check the open index through 5,000 eligible openings, including previously decided openings so their labels can be evaluated. Only query embeddings use a provider. Shadow writes the comparison record and leaves discovery and the inbox alone.
4. **Strong labels.** Use applications, active restores, and explicit saved or hand-labeled openings. Rolewatch has no separate bookmark action. Supply external saves as hand labels. Inbox visibility alone contributes no label. Use the private decisions panel for a separate comparison against the owner's applied, restored, and dismissed jobs. A dismissal is a diagnostic, and panel cases the screening contract keeps visible with a flag stay out of the dismissed count.
5. **Backtest.** On a local restore, replay exact saved query embeddings against the open posting embeddings and evaluate the same cuts. When either embedding input is missing, report that gap and run `check` on the labeled openings. Report every positive fact drop with its evidence.

## Done when

- A database test shows matching fills the cut across excluded pages, preserves openings with unread facts, and keeps live assessment reuse.
- A full search in shadow records rank and check without running title triage or screening through the shadow worker.
- The scorecard reports recall and missed positives at 1,000, 2,000, and 5,000 on one cohort, plus the share of dismissed openings excluded at each cut.
- The unit, database, and browser suites pass.

## Impact evidence

The [matching gates](matching-design.md#evaluation-per-stage) need at least 200 distinct strong positives with ranking evidence across five workspaces. Report how far the sample is below the gate, which positives fail `check`, and p95 match latency. Title-triage impact, screening yield, end-to-end recall, and screening cost move to the idx-6 cutover.

## Deploy

Run the migration. Set `INDEX_MATCH_MODE=shadow` on the worker to collect comparisons. The rollback is `off`. See the [operations guide](../OPERATIONS.md#index-matching-shadow-run).
