# 6a. Board facts

| | |
|---|---|
| Pull request title | Starts with `6a - ` |
| Batch | 6, prompted with 6b and 6c |
| Starts after | Batch 5 is merged |
| Class | Neutral. A new function with no caller in screening. |
| Paid runs | None |
| Needs the owner | Merge |

## Goal

Turn everything a board publishes as a field into posting facts, in the adapters, so that no later step parses a label or a provider payload.

## Read first

- `PostingFacts` and `merge` in `server/rolewatch/posting_facts.py`.
- `_normalize` in `server/rolewatch/collector.py`, and `structured_source_facts`, `posting_location`, and `ADAPTERS` in `server/rolewatch/boards/`.
- In `server/rolewatch/graph.py`: `posting_sources`, `remote_only_arrangement`, `applicant_country_conflict`, and `workplace_labels`. They hold the label and payload parsing that moves here.
- `Opening` in `server/rolewatch/web_postings.py`, for postings verified from employer sites.
- The adapters the job index added in idx-2c and idx-2d, and their branches in `structured_source_facts`. Where a helper you need lives inside `structured_source_facts`, extract it so both call it. `board_facts` never calls `structured_source_facts`, which block 7 deletes. A kind added after this pull request adds its own mapping, as the job index rollout's rule 9 says.

## Build

1. **`board_facts(kind, raw, posting) -> PostingFacts`** in `server/rolewatch/boards/`, pure, with one mapping per adapter in `ADAPTERS`. Each claim has source `board_field` and a `ref` naming the provider field.
   - `work_options`: the mode from the workplace field, from an employer custom field such as a role type, and from a location label that carries a mode, including labels with several parts, such as `Burlington, MA | Hybrid`, and employer custom fields such as SmartRecruiters' `Role Type`. Worksites from location fields. `hiring_area` from applicant-location fields, from the location list of a posting its board marks remote, and from a label that pairs remote with countries. A location list that also holds a Remote entry with no place, such as `Canada | Remote`, states no hiring area for the remote option.
   - `employment_types`, `pay`, `employer`, and `language`.
   - When fields in one payload disagree, the adapter decides and emits one claim. An employer-entered field wins over a generic flag. Say which field won in the `ref`.
   - A field the board does not publish leaves the fact `unstated` for this source. A payload that is missing or malformed leaves it `unread` with `read_failed`.
2. **Employer sites.** Map schema.org `JobPosting` markup, as parsed by `server/rolewatch/boards/career.py`, and the verified `Opening` fields the same way. The job index sources (`jsonld` from idx-3b, and the enterprise kinds from idx-2d) use the same parser, so this is the one mapping for that markup.
3. **Target `posting_facts_board`.** One case is a payload from the incident set. `run` calls `board_facts`. The score is facts missed and facts wrong, per field and per board kind. It makes no provider call.
4. **Tests.** For each adapter, one fixture payload with every field it can publish, and one with none.

## Leave alone

- `source_facts`, `posting_location`, and every function in `graph.py`. Block 7 deletes them.
- What `_normalize` stores. Facts are computed from the saved payload when needed, so no stored posting changes and no assessment re-versions.

## Done when

- Every key of `ADAPTERS` has a mapping, and a unit test fails when one is added without it.
- `posting_facts_board` reports no missed or wrong fact on the incident set.
- Step digests and every committed recording are unchanged.

## Impact evidence

The `posting_facts_board` scorecard, and a table of which fact fields each board kind can supply.

## Owner actions

**Before merge**

- None.

**After merge**

- None.

**At deploy**

- None. Nothing in screening calls the new function.

## Stop and report if

- A fact a setting needs is in a payload that the collector discards before `_normalize`. Name the adapter and field.
- Deciding between two fields in one payload needs the description or the user's settings. That decision belongs to `check`, so emit both claims and report it.
