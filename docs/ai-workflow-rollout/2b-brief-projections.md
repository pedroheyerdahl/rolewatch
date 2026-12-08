# 2b. Brief projections

| | |
|---|---|
| Pull request title | Starts with `2b - ` |
| Batch | 2, prompted with 2a |
| Starts after | Batch 1 is merged |
| Class | Neutral. Every model payload stays byte-identical. |
| Paid runs | None |

## Goal

Declare once which saved settings each stage's model receives, and prove with a test that every setting has an owning stage. Today five call sites each build their own projection.

## Read first

- `server/rolewatch/criteria.py`: `WORK_BRIEF_FIELDS` and `SearchCriteria`.
- The five projections: `worker.py:150` (title triage), `preferred.py:61`, `discovery.py:422-425` (planner), `discovery_leads.py:385-387` (page reader), and `screening_context` at `graph.py:508-520`.
- [The settings table](../AI_WORKFLOWS.md#22-every-saved-setting-is-checked-against-a-posting-fact).

## Build

1. **Characterize first.** Add a unit test that builds one fixed set of criteria and a profile, calls each of the five sites' projection, and asserts the exact object each one sends. Commit it passing against the current code before changing anything.
2. **Declare.** In `criteria.py`, add `STAGE_FIELDS`, a mapping from stage name to the criteria fields that stage's model receives, for `title_triage`, `preferred_search`, `discovery_planner`, `page_reader`, and `screening`. Add `stage_brief(criteria, stage)`. Replace `WORK_BRIEF_FIELDS` and the inline projections with it. Transformations at a call site, such as location names for the planner or the residence added for the page reader, stay at that call site.
3. **Coverage test.** Assert that every field of `SearchCriteria`, plus the profile settings screening uses (residence country, work authorization, languages, missing skills), is either in at least one stage of `STAGE_FIELDS` or in a `CODE_ONLY` mapping that names the function applying it without a model. The failure message names the unowned field.

## Leave alone

- Payload key names (`search_brief`, `brief`, `search_criteria`). Renaming one changes model input.
- Which fields each stage receives. If a stage receives a field that the settings table assigns elsewhere, list it in the pull request and leave it. Block 3d handles the planner.
- Prompts.

## Done when

- The characterization test from step 1 passes unchanged after the refactor.
- `rg -n "WORK_BRIEF_FIELDS" server` returns nothing.
- `python -m rolewatch.ai_steps --write` leaves the digest file unchanged.
- The unit and database suites pass.

## Impact evidence

The characterization test passing before and after, and the list of fields found at a stage the settings table does not assign them to.

## Owner actions

**Before merge**

- None.

**After merge**

- None.

**At deploy**

- None. No migration, and no behavior changes.

## Stop and report if

A projection cannot be expressed as a field list plus a call-site transformation without changing the bytes sent.
