# 5a. Facts contract and policy

| | |
|---|---|
| Pull request title | Starts with `5a - ` |
| Batch | 5, prompted with 5b |
| Starts after | Batch 4 is merged |
| Class | Neutral. New modules with no callers. |
| Paid runs | None |
| Needs the owner | Merge. The three rules under Owner actions are confirmed. |

## Goal

Define the one typed record of posting facts and the one function that applies the saved settings to it. Everything later in the rollout fills that record or calls that function. Nothing in production calls either yet.

## Read first

- [Section 2.2](../AI_WORKFLOWS.md#22-every-saved-setting-is-checked-against-a-posting-fact), [posting facts](../AI_WORKFLOWS.md#32-posting-facts), and [the funnel](../AI_WORKFLOWS.md#33-the-funnel). The field names and rules there are the contract.
- `SearchCriteria` and `STAGE_FIELDS` in `server/rolewatch/criteria.py`.
- `server/rolewatch/screening_facts.py` for pay parsing and comparison, which the pay rule reuses.
- `eligibility_result`, `applicant_country_conflict`, and `remote_only_arrangement` in `server/rolewatch/graph.py`, to see the rules being replaced. Do not import from that module.

## Build

1. **`server/rolewatch/posting_facts.py`.** Pydantic models for `PostingFacts`, `Fact`, `Claim`, `WorkOption`, `ApplicationRequirement`, `PayRange`, and `Statement`, with the fields in the spec table.
   - A `Fact` has `state` (`stated`, `unstated`, or `unread`), an `unread_cause` (`no_reader`, `read_failed`, `deferred`, or `not_run`), and `claims`.
   - A `Claim` has a value, `source` (`board_field`, `application_form`, `description`, or `research`), `ref`, and `quote`.
   - `merge(*records)` keeps every claim and resolves each fact's state: stated when any source states it, unread when a source that could state it was not read, otherwise unstated.
   - The module imports no provider, database, or graph code.
2. **`server/rolewatch/eligibility.py`.** One pure function, `check(facts, settings) -> Check`.
   - `settings` is the saved criteria plus residence country, work permissions, and blocked employers.
   - `Check` has `outcome` (`excluded` or `continue`), `criterion`, `evidence` (the claims that decided it), `needs` (for each setting still unresolved, the facts that could resolve it and that an unread source could still supply, including a fact that is stated but does not resolve the setting, such as a pay range for another market), and `unknowns` (each unresolved setting with the fact state and cause behind it).
   - Implement every hard rule in section 2.2, in the table's order, so the deciding criterion is always the first that applies. Each rule is one small function named for its setting.
   - Work options: drop options whose mode is not allowed, then rule out options by hiring area and time-zone range, then exclude when modes are stated and none remains. Apply the disagreement rule from section 2.2.
   - Authorization: a requirement of kind `work_authorization`, `citizenship`, or `sponsorship_declined` for country X sets X as the hiring area of every work option whose hiring area is unstated. The residence rule then applies, with saved permissions counted as allowed countries, so the requirement excludes only through those hiring areas. A hiring area the posting states outright for an option is kept, and the disagreement rule applies to it. An `onsite_attendance` requirement removes the remote option. A `relocation` requirement never excludes.
   - Time zones: add one table of UTC offsets per country next to `countries.json`. A country that spans several zones is inside a range when any of its zones is.
3. **Settings map.** In `criteria.py`, add `SETTING_FACTS`: each saved setting mapped to its fact fields and rule name, or to the non-funnel owner (title triage, discovery, fit, ranking). A unit test fails when a field of `SearchCriteria`, or a profile setting screening uses, is missing from it, and when a rule named there does not exist in `eligibility.py`.
4. **Tests** in `server/tests/unit/test_eligibility.py`, table-driven, with hand-written facts and no model:
   - For every rule, one case that excludes and a twin that stays.
   - Each unknown reason: unstated, each unread cause, and sources that disagree.
   - These shapes, written as facts: a board label that says hybrid for a remote-only search. Two named worksites, no remote option, and a form requiring work at a listed location. A form requiring United States work authorization for a Brazil resident with no permissions, and the same form for a resident who holds United States authorization. A remote option with no stated hiring area and no form reader, which stays visible. The same remote option with a form that asks about a United States visa, which is excluded. The same form next to a description that offers remote work from the residence country, which stays visible. A remote option whose description offers work from the residence country while a board field lists another country.
   - `check` called three times on the same input returns equal results.

## Leave alone

- `graph.py`, `jev.py`, the board adapters, and the worker. No caller is added.
- `source_facts` and its readers.
- Any rule for target work, declined duties, or missing skills. Those belong to the fit step.

## Done when

- `rg -n "import" server/rolewatch/posting_facts.py server/rolewatch/eligibility.py` shows no import of `graph`, `store`, `paid_usage`, `jev`, or a provider package.
- The settings map test and the rule tests pass.
- Step digests and every committed recording are unchanged.

## Impact evidence

The list of rules with the section 2.2 row each implements, and any row that could not be expressed as a rule over the record, with the reason.

## Owner actions

**Before merge**

- None. The owner confirmed these three rules, which the tests encode:
    1. A posting or application that asks about authorization, a visa, sponsorship, or citizenship for a country hires in that country. Confirmed.
    2. For a remote-only search, a posting that names worksites and never offers remote work is excluded. Confirmed.
    3. A remote option whose hiring area no source states takes the country of any such question as its hiring area. With no such question it stays visible, with the reason shown. Confirmed.

**After merge**

- None.

**At deploy**

- None. Nothing calls the new modules.

## Stop and report if

- A rule needs something that is not a posting fact or a saved setting. Name it.
- A setting cannot be decided from the fields in the spec table. Propose the field and stop.
