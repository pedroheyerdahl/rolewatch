# 6c. Description facts

| | |
|---|---|
| Pull request title | Starts with `6c - ` |
| Batch | 6, prompted with 6a and 6b |
| Starts after | Batch 5 is merged |
| Class | Neutral. A new step and its storage, with no caller in screening. |
| Paid runs | Baselines and recording, capped at \$3 |
| Needs the owner | Merge |

## Goal

Read every fact a description states in prose with one step that receives the posting alone, returns claims with quotes, and never returns a verdict.

## Read first

- `PostingFacts` in `server/rolewatch/posting_facts.py` and the field table in [posting facts](../AI_WORKFLOWS.md#32-posting-facts).
- `ASSESSMENT_PROMPT`, `WORK_OPTIONS_RULES`, `SCREENING_RULES`, and `matching_posting_quote` in `server/rolewatch/graph.py`. The first three show what the current prompts ask for. Reuse the last one for grounding.
- [Conventions 9 to 11](../AI_WORKFLOWS.md#4-conventions-every-step-follows) and the Jev design rules in [tooling](../AI_WORKFLOWS.md#6-tooling).

## Build

1. **`server/rolewatch/description_facts.py`** with `extract(posting) -> PostingFacts`. Input: the title and the description. No settings, no profile, no residence country.
2. **Fact groups.** One group per row below, each with its own rule text and output schema, kept in one table in the module. Every claim carries an exact quote.

   | Group | Asks |
   |---|---|
   | `work_options` | Which modes the role offers. For each: where it can be worked from, attendance terms, and any range the person must live in. A working-hours overlap is not a range. |
   | `application_requirements` | Authorization, visa, citizenship, residency, relocation, or onsite attendance the posting requires, with the country |
   | `employment` | Employment types, and whether local payroll is required with no contractor route |
   | `pay` | Each stated range with currency, period, and the market it applies to |
   | `required_languages` | Each language the posting requires, with the level when stated |
   | `role_level` | The level the posting states or describes |
   | `duties_and_skills` | Duties stated as mandatory, skills stated as required, and skills stated as preferred |
   | `primary_work` | The statements that describe what the role builds or owns |

3. **Request shape.** `EXTRACTION_GROUPING` names how groups are sent: `single` for one request with all groups, or `per_group`. Default `single`. List the step, its model constant, its engine constant, and this parameter in `ai_steps`.
4. **Grounding in code.** Drop a claim whose quote is not in the description, and count it. Normalize countries and currencies in code. Keep a pay claim's maximum and period only when `quoted_pay_terms` in `screening_facts.py` finds them in its quote. Otherwise leave the period unset, so `check` shows the range as unverified. A group the model leaves empty is `unstated`. A failed call raises, so the caller can retry it as [convention 8](../AI_WORKFLOWS.md#4-conventions-every-step-follows) requires.
5. **Saved facts.** One table for application and description facts, keyed by the step digest and the digest of what the step read: the questions of the form for application facts, and the posting's content for description facts, with no workspace key. Add one function that reads a saved result and one that writes it, in a control transaction through `store.py`. The facts describe the posting only, so every workspace and the job index reuse one read. Block 7 and the job index's [idx-4c](../job-index-rollout/idx-4c-index-facts.md) are the callers, and neither waits for the other.
6. **Target `description_facts`.** Cases are the incident set and the private fact sample. On the private sample, score only the fields with confirmed references from 5b: modes, the remote option's hiring area, and authorization country. Score per fact: missed, wrong, quotes dropped, and agreement across three runs. Report tokens and cost per posting. Run both groupings and report them side by side. Record the panel at the default and commit it.

## Leave alone

- `graph.py` and `jev.py`. Block 7 wires this step in and deletes the prompts it replaces.
- Any judgment about a user: target work, fit, eligibility.

## Done when

- A unit test asserts the request payload has no key from `SearchCriteria` or the profile.
- The panel replays in CI with zero changed cases.
- Step digests for existing steps are unchanged.
- A database test shows a saved result is read back by the same step and content digests, and missed when either changes.

## Impact evidence

The `description_facts` scorecard for both groupings: per-fact errors, run agreement, and cost per posting. Name every incident case where a fact was missed and the passage that states it.

## Owner actions

**Before merge**

- Give the agent the OpenAI evaluation key.

**After merge**

- None when the panel was recorded locally. Otherwise run Model regression on `main` with `check=record`, `target=description_facts`, `dataset=tests/fixtures/posting_facts_eval.json`, and commit the artifact as `server/tests/fixtures/recordings/description_facts/`.

**At deploy**

- Run the migration for the saved-facts table. The pull request gives the command. Nothing in screening calls the step or reads the table yet.

## Stop and report if

- Run agreement on any fact group is below 95% of cases. Report the group, the cases, and the differing answers. Do not tune the prompt against the incident set to hide it.
- A fact cannot be expressed as a claim with a quote. Name it.
