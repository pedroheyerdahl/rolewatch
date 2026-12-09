# idx-4f. Board facts in the posting version

| | |
|---|---|
| Pull request title | Starts with `idx-4f - ` |
| Batch | idx-4. Runs beside idx-4d and idx-4e. Moved here from idx-6, and idx-6 waits for it. |
| Starts after | idx-5 is merged (it is). |
| Class | Neutral for users |
| Paid runs | The location re-reads it triggers, under the existing daily budget |
| Needs the owner | Approve the re-read count and cost |

## Goal

A change to a board field that sets a fact, such as its location or workplace tag, creates a new posting version, so board facts and saved facts never describe an older version. Doing it while the index is small costs fewer re-reads than doing it at cutover.

## Build

1. Include the board fields that `board_facts` reads in the crawler's posting version.
2. Reconcile existing version references in a one-time migration. Preserve posting history, and reuse saved embeddings and saved facts when their input text is unchanged.
3. A posting whose listing has not been read in full under the new version rule since deploy keeps its board facts `unread`, so `check` never excludes on them. A known posting the crawl skips under the detail-refresh share, or a failed source read, leaves them `unread` until a later read refreshes them.
4. Number the migration as `main`'s last plus one at merge.

## Owner actions

**Before merge**

- Approve the count and cost of the location re-reads the change triggers, which the pull request reports from a restored copy.

**At deploy**

- Run the migration outside crawl windows. The previous release refuses the newer schema at startup, so the rollback is a forward fix that keeps the migration. The pull request tests the migration on a restored copy before deploy.

## Stop and report if

- The re-read would take more than a week of the daily budget.
