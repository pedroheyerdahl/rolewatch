# 1. Provider boundary

| | |
|---|---|
| Pull request title | Starts with `1 - ` |
| Batch | 1, alone |
| Starts after | Nothing. It starts from the current `main`. |
| Class | Neutral. No prompt, payload, schema, model, or limit value changes. |
| Paid runs | None |

## Goal

Give every paid call a step name, make provider calls observable and replayable at the three functions that already own them, and name the tunable literals. Everything later in the rollout measures through this.

## Read first

- `server/rolewatch/paid_usage.py`: `structured_model` and `invoke_openai` (lines 141 to 209).
- `server/rolewatch/exa_client.py`: `post` (line 31).
- `server/rolewatch/jev.py`: `evaluate` (line 65).
- `server/rolewatch/graph.py`: `screening_call_guard` (line 24) and `invoke_screening` (line 405). The guard is the pattern to copy for the observer.

## Build

1. **Observer.** Add a `ContextVar` named `provider_observer` in `paid_usage.py`, default `None`. Each of the three provider functions wraps its real request in a function and, when an observer is set, hands the observer the provider, the step, the request, the worst-case dollar cost it already computes for its reservation, and that function. The observer either calls it or returns a saved reply. With no observer set, the code path is what it is today.
   - The request is everything that determines the reply. For OpenAI that is the system prompt, the payload, the serialized JSON schema, the model, and the reasoning effort. A schema edited without a rename, or a changed reasoning effort, must produce a different request. For Exa it is the endpoint and payload. For Jev it is the model, state, and questions.
   - A reply must survive a round trip through JSON with its parsed output, refusal or parse failure, input and output tokens, dollars, and latency.
   - `jev.evaluate` on `main` computes no cost and makes no reservation. Give it the per-token rate and worst-case request cost that the `screening-eval-iteration` branch defines (`INPUT_TOKEN_COST` and `MAX_REQUEST_COST` in `jev.py` at `1a32c73`), and read input tokens from the reply. They feed the observer only. Jev joins the provider ledger in block 3a.
   - `invoke_openai` attaches its usage callback only when a workspace is bound (line 174). Attach it whenever an observer is set, so a benchmark without a workspace still sees tokens and cost.
2. **Step names.** Add a required keyword `step` to `invoke_openai`, `invoke_screening`, `exa_client.post`, `exa.search`, `exa.career_subpages`, `exa_client.get_live_pages`, and `jev.evaluate`. Pass these names:

   | Call site | Step |
   |---|---|
   | `graph.py:421` in `triage_titles` | `title_triage` |
   | `graph.py:628` in `evaluate` | `screening_assessment` |
   | `graph.py:648` | `pay_confirmation` |
   | `graph.py:682`, by finding type | `preference_confirmation`, `requirement_confirmation`, `qualification_confirmation` |
   | `graph.py:752` in `check_eligibility` | `eligibility_followup` |
   | `discovery.py:475` in `run_search_agent` | `discovery_planner` |
   | `discovery.py:139` in `suggest_search_targets` | `search_suggestions` |
   | `web_postings.py:233` in `verify_pages` | `page_reader` |
   | `preferred.py:114` | `preferred_selection` |
   | `resume.py:124` | `resume_extraction` |
   | `application_stats.py:222` | `skill_analysis` |
   | `exa.search` from `discovery.search_batch` | `discovery_search` |
   | `exa.search` at `preferred.py:99` | `preferred_search` |
   | `exa.career_subpages` at `preferred.py:101` | `preferred_careers` |
   | `exa.search` at `jobgether.py:79` | `offer_lookup` |
   | `exa_client.get_live_pages` | `page_fetch` |
   | `employer._research` | `eligibility_research` |
   | `jev.title_choices` | `jev_title_choice` |
   | `jev.assess_posting` | `early_exclusion` |

3. **Telemetry.** Add `step` to the `openai_input_usage` event (`paid_usage.py:205`), to `stage("model_call")` (`graph.py:409`), and to `stage("exa_request")` in `exa_client.py`. Leave the `provider_usage` table alone.
4. **Per-step model constants.** `graph.py` and `discovery.py` hold several steps each. Give each step there its own constant that equals `OPENAI_MODEL`: `TITLE_TRIAGE_MODEL`, `ASSESSMENT_MODEL`, `CONFIRMATION_MODEL`, and `ELIGIBILITY_MODEL` in `graph.py`, and `PLANNER_MODEL` and `SUGGESTION_MODEL` in `discovery.py`. Single-step modules keep reading `OPENAI_MODEL`.
5. **Named parameters.** Replace these literals with module constants of the same value: the reader turn count at `web_postings.py:225`, the page character window at `web_postings.py:231`, the URLs per follow fetch at `web_postings.py:212`, the leads per batch at `discovery_leads.py:399`, the `inspection_limit=8` that `search_companies` passes to `verify_web_leads` in `preferred.py`, the leads shown to the planner at `discovery.py:447`, and the research result count and text length at `employer.py:24-25`.
6. **Step table and digests.** Add `server/rolewatch/ai_steps.py` with one entry per step: its prompt constants, output schema, model constant, and parameter constants. Name each constant by the module whose functions read it. `discovery.py` imports `DISCOVERY_MAX_SEARCHES` from `config`, so the entry is `discovery.DISCOVERY_MAX_SEARCHES`. An override set on `config` would never reach the loop. `digests()` returns a SHA-256 per step over those values. `python -m rolewatch.ai_steps --write` writes `server/tests/fixtures/ai_step_digests.json`.
7. **Tests** in `server/tests/unit/test_ai_steps.py`:
   - The committed digests equal `digests()`. The failure message says the step changed, that the pull request needs a paired scorecard for it, and how to regenerate the file.
   - Every `step="..."` literal under `server/rolewatch` is a key in the step table. Find the literals with `ast`.
   - No module under `server/rolewatch` imports a listed constant by name from its listed module. That import would hold a second binding an override cannot reach.
   - With a stub in place of the network, an observer that records one OpenAI, one Exa, and one Jev call can replay each and return an equal result.

## Leave alone

- Prompt text, payload construction, schemas, model names, and every limit value.
- The `provider_usage` schema and any migration.
- `matcher_replay.py`, apart from passing `step` where it calls a changed function.
- New dependencies.

## Done when

- `step` is keyword-only with no default on all seven functions, so a call without it raises.
- The unit and database suites pass.
- `python -m rolewatch.ai_steps --write` leaves the committed digest file unchanged.

## Impact evidence

State that no prompt constant, schema class, or payload expression changed, and list each new constant with the literal it replaced. A reviewer checks both in the diff.

## Owner actions

**Before merge**

- None.

**After merge**

- None.

**At deploy**

- None. No migration, and no behavior changes.

## Stop and report if

- A call reaches a provider outside the three functions.
- A reply cannot be serialized without changing what the caller receives.
