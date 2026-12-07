# 3f. Profile workflows

| | |
|---|---|
| Pull request title | Starts with `3f - ` |
| Batch | 3, prompted with 3a to 3e |
| Starts after | Batch 2 is merged |
| Class | Data and targets. No production code. |
| Paid runs | Three baselines, capped at \$1 |

## Goal

Give résumé import, search suggestions, and application skill analysis each a synthetic panel, a target, and a baseline, so a change to any of them can be measured alone.

## Read first

- `model_suggestions` in `server/rolewatch/resume.py` (line 122).
- `suggest_search_targets` in `server/rolewatch/discovery.py` (line 125).
- `analyze_postings` in `server/rolewatch/application_stats.py` (line 220).
- Sections 5.7 to 5.9 of [AI workflows](../AI_WORKFLOWS.md#57-résumé-import).

## Build

1. **Target `resume_extraction`.** Panel `server/tests/fixtures/resume_eval.json`: at least eight synthetic résumés as plain text in varied layouts (reverse chronological, skills-first, two roles at one employer, a role with no bullets, a non-English section, dates in several formats). Each lists the expected roles with their responsibilities, skills, education, certifications, and languages. Scores: field recall by kind, responsibilities attached to the wrong role, the share of model output that grounding rejects, and latency. The primary error is a missed or misattributed field.
2. **Target `search_suggestions`.** Panel `server/tests/fixtures/suggestions_eval.json`: at least eight synthetic profiles, each with two different directions and one empty direction. Code scores duplicates, suggestions that copy a past title verbatim, and latency. Jev judges two questions per suggestion through `jev.evaluate` with step `eval_judge`: whether it follows the stated direction, and whether the profile supports it. The primary error is a suggestion the profile does not support. Without an AI Gateway key, report the code scores and mark the judged scores unavailable.
3. **Target `skill_analysis`.** Panel `server/tests/fixtures/skill_analysis_eval.json`: at least twelve synthetic postings with known skill mentions, marked required or preferred, and a profile with fact IDs. Scores: skills found, required and preferred told apart, fit classified correctly, claims that cite no supporting fact, and whether each batch returns every posting. The primary error is an unsupported claim.
4. **Recordings.** Record each panel and commit the recordings. Record `search_suggestions` with the AI Gateway key, so its baseline holds the judged scores. Without them its primary error count is empty, and a later change to that step scores as inconclusive. The fixture names do not follow `<target>_eval.json`, so document the `dataset` value for each target next to the Model regression instructions in `docs/DEVELOPMENT.md`.

## Leave alone

- `resume.py`, `discovery.py`, and `application_stats.py`.
- Real résumés and real postings. The panels are synthetic.

## Done when

- The three targets replay in CI with no keys.
- Each panel's cases are distinct from one another and from the screening panel.

## Impact evidence

The three baseline scorecards.

## Owner actions

**Before merge**

- Give the agent the OpenAI and AI Gateway evaluation keys.

**After merge**

- None when the agent recorded all three panels locally with both keys. For each panel that is missing, or for `search_suggestions` recorded without the AI Gateway key:
  - Run Model regression on `main` with `check=record`, `target=resume_extraction`, `dataset=tests/fixtures/resume_eval.json`, and commit the downloaded recording as `server/tests/fixtures/recordings/resume_extraction/` in a follow-up pull request.
  - Run Model regression on `main` with `check=record`, `target=search_suggestions`, `dataset=tests/fixtures/suggestions_eval.json`, and commit the downloaded recording as `server/tests/fixtures/recordings/search_suggestions/` in a follow-up pull request.
  - Run Model regression on `main` with `check=record`, `target=skill_analysis`, `dataset=tests/fixtures/skill_analysis_eval.json`, and commit the downloaded recording as `server/tests/fixtures/recordings/skill_analysis/` in a follow-up pull request.

**At deploy**

- None. No production code changes.

## Stop and report if

A target cannot call its production function without a database or a workspace. Name the dependency. Do not restructure the production module.
