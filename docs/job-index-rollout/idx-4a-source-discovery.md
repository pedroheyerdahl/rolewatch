# idx-4a. Source discovery agent

| | |
|---|---|
| Pull request title | Starts with `idx-4a - ` |
| Batch | idx-4, prompted with idx-4b and idx-4c. Wave D, alongside AI workflow rollout 7. |
| Starts after | idx-3 is merged |
| Class | Behavior-changing for the index |
| Paid runs | Paired runs, capped at \$10, then the daily budget in production |
| Needs the owner | The daily budget |

## Goal

Grow the registry every day. The agent looks for sources the index lacks, never for jobs: an employer's careers site, a board on an ATS the harvest missed, a national board with markup, a feed. Every source it adds is read on every crawl after that, so its spend compounds.

## Read first

- `run_search_agent`, `PROMPT`, and `DiscoveryStep` in `server/rolewatch/discovery.py`, and the page reader in `server/rolewatch/web_postings.py`. Reuse the loop's planning, resume, and empty-step handling, not its job-level goals.
- `server/rolewatch/jobgether.py`, which resolves an aggregator offer to the employer's posting.
- The misses that idx-2b writes under `data/evals/index-misses/` and stores after each scheduled audit.
- [Adaptive discovery](../AI_WORKFLOWS.md#52-adaptive-discovery) and [verification](../AI_WORKFLOWS.md#54-verification-and-the-page-reader).

## Build

1. **Inputs.** Each day the agent receives: openings the bench missed, grouped by employer and country; aggregator results from Adzuna, Careerjet, Jooble, and Google Jobs for a rotating panel of country and occupation queries, minus employers already in the registry; and registry gaps from idx-2b, the countries and occupation families with the lowest estimated coverage.
2. **Actions.** Search with Exa, or with Exa Websets or Parallel FindAll for lists of employers that match a country and occupation. Inspect a page with the page reader. Propose a source with its kind and URL. A proposed source is validated by one read through its adapter and registered with origin `discovery` only if the read yields an opening.
3. **Steps and budget.** Steps named `source_discovery_planner`, `source_discovery_search`, and `source_discovery_list` in `ai_steps`. The daily budget is `SOURCE_DISCOVERY_DAILY_USD`, read from the environment with no default in hosted mode, and enforced by reservation against the index workspace's ledger. The agent stops for the day when the next call would exceed it.
4. **Unresolved employers.** An employer with openings in aggregator results and no found source is kept with its evidence and retried with a backoff, so the agent does not spend on it every day.
5. **Eval target `source_discovery`.** A case is a day's inputs from a frozen snapshot. Run it against a disposable database with live search and a shared `--cache`. Report sources added, openings those sources yield on their first read, bench misses they cover, and cost per new opening.

## Leave alone

- Per-user discovery, which idx-5 removes.
- Adapters. A source with no adapter is recorded for idx-4b.

## Done when

- A database test shows a proposed source is registered only after a read yields an opening.
- A test shows the agent stops at the daily budget.
- A test shows an unresolved employer is not retried before its backoff.
- The unit and database suites pass.

## Impact evidence

The `source_discovery` scorecard at three daily budgets (the owner's figure, half, and double), run close together on one cache: sources added, openings added, bench misses covered, and incremental cost per additional opening between arms.

## Owner actions

**Before merge**

- Set the starting daily budget. The proposal is \$50.
- Give the agent evaluation keys for OpenAI, Exa, and any aggregator API used.

**After merge**

- None.

**At deploy**

- Set `SOURCE_DISCOVERY_DAILY_USD` and the aggregator keys on the worker, and check that the Exa and OpenAI daily call limits cover the budget. The rollback is setting the budget to 0.

## Stop and report if

- In the paired runs, the median added source yields no opening on its second crawl.
