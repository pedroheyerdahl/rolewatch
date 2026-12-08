# 5b. Cases and funnel data

| | |
|---|---|
| Pull request title | Starts with `5b - ` |
| Batch | 5, prompted with 5a |
| Starts after | Batch 4 is merged |
| Class | Data only. No production code. |
| Paid runs | None. Form reads are free. |
| Needs the owner | A current hosted database restored locally, the list of wrongly shown postings, and fact labels for about 60 postings |

## Goal

Build the cases every later block is judged against, and measure the funnel on current data so the stage order rests on numbers.

## Read first

- [Posting facts](../AI_WORKFLOWS.md#32-posting-facts), [section 2.2](../AI_WORKFLOWS.md#22-every-saved-setting-is-checked-against-a-posting-fact), and [datasets and references](../AI_WORKFLOWS.md#74-datasets-and-references). Use the field names in the spec table exactly.
- `server/tests/fixtures/screening_challenge.json` for the case format, and `server/rolewatch/evals/screening_sample.py` for the sampling pattern.
- `server/rolewatch/boards/application.py` for the form reader.

## Build

1. **Incident set.** `server/tests/fixtures/posting_facts_eval.json`, synthetic. One case is a posting: its board kind and payload, its description, its application form as a list of questions with required flags and options, the expected facts, and for one or more settings profiles the expected decision and criterion.
   - Rewrite every posting the owner reported as wrongly shown, and each one that was correctly kept, with employer names and text changed. Give each excluded case a twin that must stay visible.
   - Add pairs until every rule in section 2.2 has one, and every unknown reason has a case.
   - Include forms in at least fifteen cases, covering authorization, visa sponsorship, citizenship, residency, relocation, work at a listed location, and forms with none of these.
   - Every case sets `"split": "challenge"` and a `"group"` shared with its twin.
2. **Private fact sample.** A builder module, `server/rolewatch/evals/posting_facts_sample.py`, with its own entry point:

   ```sh
   python -m rolewatch.evals.posting_facts_sample --build ../data/evals/posting-facts --workspace <uuid> --size 200 --seed 1
   ```

   It draws current postings stratified by board kind and by workspace, at most three per employer, and saves each posting with its board payload, its form when a reader exists, and the production result. It writes a review sheet for 60 of them with three columns prefilled from production for the owner to confirm or correct: the modes offered, the hiring area of the remote option, and the country any authorization requirement names. Only confirmed rows are references.
3. **Funnel report.** The same module, with `--report`, reads the restored database and writes `docs/ai-workflow-rollout/results/5b.md` with counts only:
   - Share of screened postings excluded by each criterion, and at which stage.
   - Share of visible postings whose location is unknown.
   - For each fact field and board kind, how often a board field supplies it, and how often the description contradicts it.
   - Share of postings on a board with a form reader, and how often the read succeeds.
   - Model calls, tokens, and cost per posting today, split by excluded and kept.

   Report every share for all workspaces and for each workspace with at least 500 assessments, because one workspace held 99% of them on December 1.

   From those, state the expected share of postings each funnel stage would end, and whether the order of stages 2 and 3 in the spec holds.

## Leave alone

- Production modules, the existing panels, and their recordings.
- The sealed `data/evals/screening-sample/`. Do not open it.

## Done when

- A unit test checks every expected fact in the incident set against the list of field names in the spec. It needs no model and does not import `posting_facts.py`, which block 5a is writing at the same time.
- The builder is deterministic for a seed and writes only under `data/evals/`.
- The report is committed and holds no posting text, employer name, or URL.

## Impact evidence

The incident set's coverage table: each rule and unknown reason with its case IDs. The funnel report.

## Owner actions

**Before merge**

- Restore a current hosted database locally.
- Give the agent the URL of every posting you reported as wrongly shown, and the ones you confirmed as correctly kept.
- Confirm or correct the 60 rows in the review sheet.

**After merge**

- Read the funnel report. If it contradicts the stage order in the spec, say so before batch 6 is prompted.

**At deploy**

- None.

## Stop and report if

- A reported posting is closed and its saved copy lacks the description or the form. List which.
- Fewer than 150 current postings have a saved board payload.
