# idx-4c. Match on posting facts

| | |
|---|---|
| Pull request title | Starts with `idx-4c - ` |
| Batch | idx-4, prompted with idx-4a and idx-4b. Wave D, alongside AI workflow rollout 7. |
| Starts after | idx-3 is merged, and AI workflow rollout batch 6 is merged |
| Class | Behavior-changing, shadow only. Live runs and inboxes behave as on `main`. |
| Paid runs | None |
| Needs the owner | Merge |

## Goal

Keep the match step's candidate slots for openings a workspace can take. Drop a candidate when `check` excludes it on facts the board already published, before title triage or screening spend anything on it.

## Read first

- `index_match.py` from idx-3a.
- `PostingFacts` in `server/rolewatch/posting_facts.py`, `check` in `server/rolewatch/eligibility.py`, and `board_facts` in `server/rolewatch/boards/`.
- [Posting facts](../AI_WORKFLOWS.md#32-posting-facts) and [the funnel](../AI_WORKFLOWS.md#33-the-funnel).

## Build

1. **Filter.** After the SQL filter and the vector ranking, compute `board_facts` from each candidate's current version `raw` and apply `check` with the workspace's settings. Drop the candidates it excludes. Keep those whose facts are unstated or unread. Rank a named multiple of `MATCH_CANDIDATES` before filtering so the step still returns up to `MATCH_CANDIDATES` openings.
2. **No new storage.** Board facts are computed from `raw`. Application and description facts stay in the table block 7 adds. Do not add a facts table to `rolewatch_index`.
3. **Shadow report.** Add to idx-3a's shadow record the share of ranked candidates `check` dropped, by criterion, and every dropped opening that the workspace's screening left visible, with the deciding claim.

## Leave alone

- `check`, `board_facts`, and the screening graph. A wrong exclusion that traces to a rule or a mapping is reported, not fixed here.
- Title triage and the live inbox.

## Done when

- A database test shows a candidate excluded on board facts is dropped and one with an unstated fact is kept.
- A test shows the step still returns `MATCH_CANDIDATES` openings when the filter drops some.
- The unit and database suites pass.

## Impact evidence

One week of shadow records: share dropped by criterion, match latency before and after, and the list of dropped openings that screening kept visible. That list should be empty once block 7 has merged.

## Owner actions

**Before merge**

- None.

**After merge**

- None.

**At deploy**

- None. The filter runs only when `INDEX_MATCH_MODE` is `shadow`. The rollback is reverting the pull request.

## Stop and report if

- A dropped opening is visible in that workspace's inbox after block 7 has merged. Name the opening, the fact, and its source.
