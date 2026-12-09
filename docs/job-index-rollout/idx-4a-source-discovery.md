# idx-4a. Source discovery agent

| | |
|---|---|
| Pull request title | Starts with `idx-4a - ` |
| Batch | idx-4. Runs beside idx-3a, idx-4b, and idx-4c. |
| Starts after | idx-2b is merged (it is). Nothing in idx-3 is needed. |
| Class | Behavior-changing for the index |
| Paid runs | Paired runs, capped at \$10, then the daily budget in production |
| Needs the owner | Aggregator keys. The daily budget is set: \$1.50 (owner, 2026-12-09). |

## Goal

Grow the registry every day. The agent looks for sources the index lacks, never for jobs: an employer's careers site, a board on an ATS the harvest missed, a national board with markup, a feed. Every source it adds is read on every crawl after that, so its spend compounds.

This is the coverage priority. In idx-2b's first scorecard, 98% of licensed misses were at employers the index had never read. The index must find openings at companies nobody listed in advance, as per-user search does today, before idx-6 can replace that search. [Coverage gate](README.md#coverage-gate)

## Read first

- `run_search_agent`, `PROMPT`, and `DiscoveryStep` in `server/rolewatch/discovery.py`, and the page reader in `server/rolewatch/web_postings.py`. Reuse the loop's planning, resume, and empty-step handling, not its job-level goals.
- `server/rolewatch/jobgether.py`, which resolves an aggregator offer to the employer's posting.
- The misses that idx-2b writes under `data/evals/index-misses/` and stores after each scheduled audit.
- [Adaptive discovery](../AI_WORKFLOWS.md#52-adaptive-discovery) and [verification](../AI_WORKFLOWS.md#54-verification-and-the-page-reader).

## Build

1. **Inputs.** Each day the agent receives: openings the bench missed in every sample, grouped by employer and country, with misses from `user_finds` first because those are openings per-user search already finds; aggregator results from Adzuna, Careerjet, Jooble, and Google Jobs (where a key and daily limit are set) for a rotating panel of country and occupation queries, minus employers already in the registry; and registry gaps from idx-2b, the countries and occupation families with the lowest estimated coverage.
2. **Actions.** Search with Exa, or with Exa Websets or Parallel FindAll for lists of employers that match a country and occupation. Inspect a page with the page reader. Propose a source with its kind and URL. A proposed source is validated by one read through its adapter and registered with origin `discovery` only if the read yields an opening.
3. **Steps and budget.** Steps named `source_discovery_planner`, `source_discovery_search`, and `source_discovery_list` in `ai_steps`. The daily budget is `SOURCE_DISCOVERY_DAILY_USD`, read from the environment with no default in hosted mode, and enforced by reservation against the index workspace's ledger. The agent stops for the day when the next call would exceed it.
4. **Unresolved employers.** An employer with openings in aggregator results and no found source is kept with its evidence and retried with a backoff, so the agent does not spend on it every day.
5. **Eval target `source_discovery`.** A case is a day's inputs from a frozen snapshot. Each arm runs live in its own disposable database with `--dataset` and `--max-usd` and pays for its own searches, since a cached reply would skip the budget's reservations. It crawls the sources it added once, as the worker does. Report sources added, openings that crawl saves, bench misses they cover, and cost per new opening.
6. **Count only what the index could serve.** The coverage bench is this prompt's measure, so it also owns this fix to it. `lookup` in `index_coverage.py` today counts a matching opening in any state, but matching serves only open ones. Save on each `user_finds` reference the time per-user search first found it, the earliest of its runs in the sample's window. The reference counts as found only when any opening that matches it was open within `FIND_GRACE` of that time, a named constant of 24 hours so one crawl's lag is not a miss (idx-2b's freshness measures lag apart): `first_seen` no later than the find plus the grace, and `closed_at` empty or after the find. An opening that closed later still counts, because it closed for everyone. A reference whose matches all fail this test is a miss with cause `not_open_when_found`, reported apart from `not_in_index`.

## Leave alone

- Per-user discovery, which idx-6 removes.
- Adapters. A source with no adapter is recorded for idx-4b.

## Done when

- A database test shows a proposed source is registered only after a read yields an opening.
- A test shows the agent stops at the daily budget.
- A test shows an unresolved employer is not retried before its backoff.
- A database test shows a `user_finds` reference matched only to an opening first seen more than `FIND_GRACE` after the find, or closed before it, counts as a miss, and one matched to an opening that closed after the find counts as found, as does one with an older closed match and a newer open one.
- The unit and database suites pass.

## Impact evidence

The `source_discovery` scorecard at three daily budgets (the owner's figure, half, and double), run close together, each live: sources added, openings added, bench misses covered, and incremental cost per additional opening between arms.

## Owner actions

**Before merge**

- Give the agent evaluation keys for OpenAI, Exa, and any aggregator API used.

**After merge**

- None.

**At deploy**

- Set `SOURCE_DISCOVERY_DAILY_USD` and the aggregator keys on the worker, and check that the Exa and OpenAI daily call limits cover the budget. The rollback is setting the budget to 0.

## Stop and report if

- In the paired runs, the median added source yields no opening on its second crawl.
