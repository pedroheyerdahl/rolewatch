# Code review behind the rollout

This is the review of `main` at `9c497e9` and PR #275 at `1a32c73` that the work items answer. It is a snapshot and is deleted with this folder. The pipeline needs a focused consolidation, concentrated in posting screening and in how steps are identified and measured. Discovery, verification, and the provider plumbing are structurally sound and unmeasured. File references are to `main`.

## What to keep

- **One invocation path per provider.** Every OpenAI call goes through `invoke_openai`, every Exa call through `exa_client.post`, and every Jev call through `jev.evaluate`. Each reserves a worst-case cost before the request and settles from reported usage. [paid_usage.py](../../server/rolewatch/paid_usage.py) · [exa_client.py](../../server/rolewatch/exa_client.py)
- **Grounding in code.** Quotes must appear in the posting, fact IDs must exist, pay is parsed by one shared function, and résumé fields must appear literally in the document. Models propose and code verifies.
- **A shared screening policy.** `apply_screening_findings` and `eligibility_result` already serve both the Luna graph and the Jev path. [graph.py](../../server/rolewatch/graph.py)
- **The discovery loop.** It plans from earlier results, runs bounded searches, and resumes from receipts saved in Postgres. [discovery.py](../../server/rolewatch/discovery.py)
- **Recovery from saved input.** An interrupted assessment reruns from its stored envelope, so the graph needs no checkpointer.
- **Paired replay.** `matcher_replay` compares a baseline and a candidate on identical input digests and checks the evidence behind exclusions. [matcher_replay.py](../../server/rolewatch/matcher_replay.py)

## Every AI step and its benchmark coverage

| Step | Owner | Provider | Scored by a benchmark today |
|---|---|---|---|
| Title triage | `graph.triage_titles`, called per board from the worker | Luna | No. Only a Jev comparison on saved samples. |
| Structured facts gate | `graph.facts_gate` | Code | Unit tests |
| Early exclusion on full postings (PR #275) | `jev.assess_posting`, composed in `worker.process_assessment` | Jev | Alone, through `--engine jev`. The composed route is not runnable. |
| Full assessment | `graph.evaluate` | Luna | Yes: history replay, the 35-case panel, opt-in model tests |
| Pay, preference, requirement, and qualification confirmations | A closure inside `graph.evaluate` | Luna | Implicitly. They count toward the call cap and are not scored. |
| Location confirmation (PR #275) | `graph.check_eligibility` and `jev.assess_posting` | Luna, Jev | No |
| Eligibility research and follow-up | `employer.research`, `graph.check_eligibility` | Exa, Luna | No. Disabled in the fixture panel. |
| Discovery planner | `discovery.run_search_agent` | Luna | No |
| Discovery search | `exa.search` | Exa | No |
| Preferred-employer search and lead selection | `preferred.search_companies` | Exa, Luna | No |
| Jobgether resolution | `jobgether.employer_leads` | Exa | No |
| Page fetch and page reader | `exa_client.get_live_pages`, `web_postings.verify_pages` | Exa, Luna | No |
| Search suggestions | `discovery.suggest_search_targets` | Luna | No |
| Résumé extraction | `resume.model_suggestions` | Luna | No |
| Application skill analysis | `application_stats.analyze_postings` | Luna | No |

Thirteen OpenAI call sites, six Exa call sites, and the Jev path exist. One of them has a scored benchmark.

## Where the structure has drifted

1. **The posting assessment has two implementations, and the route that composes them cannot be benchmarked.** The Luna path is `graph.evaluate`. The Jev path is `jev.assess_posting`, which builds its own questions and starts every card as needs review. PR #275 composes the two in `worker.process_assessment`, while `matcher_replay --engine jev` runs Jev alone and the fixture panel always disables research. A passing Jev panel therefore says nothing about recommendations, questions, or research.

2. **The policy calls the model.** `apply_screening_findings` receives a `confirm` callback that issues further model calls from inside rule application, one at a time, each with a 40-second timeout, up to ten per posting. The Jev path passes no callback, so its pay exclusions apply unconfirmed and a qualification conflict is unreachable. A confirmation cannot be scored or tuned separately in either engine. [graph.py:600](../../server/rolewatch/graph.py)

3. **Criterion rules are written twice.** Role level, local payroll, missing skill, required duty, pay, employer headquarters, and primary work each have one wording in `graph.py` or `criteria.py` and another in `jev.py`. PR #275 shares the local payroll rule and leaves the rest. A rule change has to be made in two places, and any drift appears in a benchmark as a model disagreement.

4. **The Search Brief reaches models in five shapes under three names.** Title triage and preferred search send three fields as `search_brief`, the planner sends eleven as `brief`, the page reader sends four or five as `brief`, and screening sends the full set as `search_criteria`. The planner receives `exclude_local_payroll` and its prompt never mentions it. The settings table in [AI workflows](../AI_WORKFLOWS.md#22-every-saved-setting-applies-at-the-stage-that-owns-it) cannot be audited while the projection per stage is implicit.

5. **Failure handling is uneven and partly invisible.** Confirmations of a mandatory requirement retry or defer the whole assessment, while pay confirmation and the eligibility follow-up keep the result and add an issue. That split is deliberate and documented in the architecture, and it stays. The planner does not catch a refusal or a parse failure, which would fail the whole run. The page reader catches everything. Only three issue categories are persisted, so a model refusal, a deferred pay confirmation, and a failed eligibility follow-up leave no trace on the run. In PR #275 the worker also catches every provider error from the Luna stage and saves the Jev-only card as complete, where Luna-only mode would retry three times.

6. **No step has an identity.** Usage events carry no step name, the cost ledger is keyed by workspace, day, and provider, no step can run a different model from the others, and `matcher_replay` reports cost as null whenever a call was made. Cost per step cannot be read from production or from a benchmark. Title triage counts against the daily screening allowance because it reuses the screening wrapper, while the planner, the page reader, and preferred selection do not.

7. **Cache keys name the wrong thing.** `SEARCH_MODEL` is a constant for a model that no call uses. It exists to keep saved assessment versions and title decisions stable. PR #275 goes the other way and adds the engine to the screening policy key, which re-screens up to 100 visible inbox openings per search after a switch. Those openings receive a Luna result in both modes, so the re-screen changes nothing, and Jev's own exclusions are not re-screened.

8. **Title triage sends a whole board in one call.** There is no batch cap, so a 295-title board is one request and one parse failure passes every title through. Its token usage is discarded.

9. **The tunable parameters are unnamed literals.** Four reader turns, 12,000 characters per page, ten leads per batch, eight inspections per preferred company, 64 leads shown to the planner, and eight research results of 4,500 characters are written inline. A benchmark can only sweep what has a name.

10. **Remnants of earlier iterations remain.** These include a pricing row and fallback for the unused model, a `review_question` field that is read and never written, compatibility branches for archived records and older results, and a `ROLEWATCH_JEV_SHADOW` flag that runs no shadow model and only saves a title sample for a manual command.

The churn explains the drift: `graph.py` and `worker.py` took 57 and 75 commits in three weeks. The fixes are mostly moves and deletions.
