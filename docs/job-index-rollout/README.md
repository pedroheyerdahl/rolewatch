# Job index rollout

This folder is temporary. It holds one prompt per block of work that moves Rolewatch from a search per user to one shared job index that every workspace screens against. Prompt 5 replaces this folder with standing sections in [the architecture](../ARCHITECTURE.md) and [AI workflows](../AI_WORKFLOWS.md), and prompt 6 deletes it.

Each prompt is self-contained and is handed to one agent as written.

## Goal

Run one or two crawls a day that come as close as possible to every job posted that day, and store the results cleaned and deduplicated in one database. Each workspace then only matches and screens against that index. Coverage is the priority, and it is global: no prompt scopes coverage to the markets or work that current users want.

The agent's job moves from finding jobs to finding sources. A source is a place that publishes jobs: an ATS board, an enterprise career site, a site with schema.org `JobPosting` markup, or a public employment-service feed. A deterministic crawler reads every known source on each crawl, so coverage compounds instead of being rediscovered on every run.

```text
sources ──► crawl ──► standard posting ──► dedup and embed ──► shared index
                                                                    │
                    per workspace: brief ──► filter and rank ──► screening ──► inbox
```

The cut follows the boundary in [pipeline and boundaries](../AI_WORKFLOWS.md#3-pipeline-and-boundaries). Adapters, the standard posting, and the screening graph keep their contracts. Lead generation and verification become global. Decisions, assessments, and application history stay private to the workspace under row-level security.

## How the numbering works

Prompts carry an `idx-` prefix so they never collide with other rollouts. A number is a batch. Every prompt with the same number starts from the same `main`, and the whole batch merges before the next number is prompted. A letter is one prompt and one pull request inside the batch.

```text
idx-1 ─► idx-2 (a to d) ─► idx-3 (a to d) ─► idx-4 (a to c) ─► idx-5 ─► idx-6
```

No prompt depends on another prompt in its own batch.

## Order

| Batch | Prompt | What it delivers | Class | Paid cap | Needs the owner |
|---|---|---|---|---|---|
| **idx-1** | [idx-1. Index foundation](idx-1-index-foundation.md) | Global schema, source registry seeded from workspaces, twice-daily crawl with existing adapters, closures on complete reads only, id and URL dedup | Neutral for users | \$0 | Migration |
| **idx-2** | [idx-2a. Registry harvest](idx-2a-registry-harvest.md) | ATS boards harvested from the Common Crawl URL index, validated and registered | Neutral for users | \$0 | Merge |
| | [idx-2b. Coverage bench](idx-2b-coverage-bench.md) | `index_coverage` target: recall against user finds, licensed sample, audit panel, capture and recapture, freshness, spend | Tooling | \$25 | Licensed sample, evaluation keys |
| | [idx-2c. More ATS adapters](idx-2c-ats-adapters.md) | Recruitee, Personio, BambooHR, JazzHR, Rippling, Pinpoint, and other public board feeds | Neutral for users | \$0 | Merge |
| | [idx-2d. Enterprise career sites](idx-2d-enterprise-sites.md) | Workday tenant discovery, iCIMS, SAP SuccessFactors, Oracle Recruiting Cloud and Taleo | Neutral for users | \$0, plus Railway Pro or a proxy if throttled | Fixed IP or proxy, merge |
| **idx-3** | [idx-3a. Match from the index](idx-3a-match-from-index.md) | Workspace runs filter and rank the index and feed today's triage and screening, in shadow next to discovery | Behavior-changing, shadow only | \$10 | Merge |
| | [idx-3b. Structured-data sites](idx-3b-structured-data-sites.md) | `JobPosting` JSON-LD crawled from sitemaps | Neutral for users | \$0 | Merge |
| | [idx-3c. Public employment services](idx-3c-employment-services.md) | National vacancy feeds with open or keyed APIs | Neutral for users | \$0 | API keys and terms per feed |
| | [idx-3d. Semantic dedup](idx-3d-semantic-dedup.md) | Field match, embedding similarity, model check on close pairs | Behavior-changing | \$5 | Merge |
| **idx-4** | [idx-4a. Source discovery agent](idx-4a-source-discovery.md) | Daily agent with a fixed budget that turns misses and aggregator results into registry sources | Behavior-changing | Daily budget | Set the daily budget |
| | [idx-4b. Long-tail extractors](idx-4b-long-tail-extractors.md) | Model-written extractors for sites with no ATS and no markup, regenerated on drift | Behavior-changing | \$10 | Merge |
| | [idx-4c. Match on posting facts](idx-4c-match-on-facts.md) | The match step drops candidates that `check` excludes on their board facts, in shadow | Behavior-changing, shadow only | \$0 | Merge |
| **idx-5** | [idx-5. Cutover](idx-5-cutover.md) | The index is the only source for runs; per-user discovery removed | Behavior-changing | \$20 | Gate decision |
| **idx-6** | [idx-6. Cadence and spend review](idx-6-cadence-and-spend.md) | Bench-driven decision on crawl frequency and discovery budget, folder deleted | Tooling | \$10 | Decide cadence and budget |

## Running alongside the AI workflow rollout

This section schedules the job index against the AI workflow rollout, which is still running. The AI workflow rollout's block 9 deletes its own folder, so nothing else here depends on it.

Both rollouts share one record of posting facts, defined in [AI workflows](../AI_WORKFLOWS.md#32-posting-facts). Board facts are computed from each version's saved `raw` by `board_facts` from 6a. Application and description facts are saved once per posting version by block 7 and reused by every workspace. Matching filters on board facts with the same `check` function screening uses. No index prompt defines a second shape for the same facts.

The two rollouts run as interleaved waves. In each wave, one rollout batch and one index batch start from the same `main` and touch different code. A wave is finished when both batches are merged or closed. Within a wave, merge the rollout's pull requests first, then rebase and merge the index ones.

| Wave | AI workflow rollout | Job index | Why they don't clash |
|---|---|---|---|
| 0 | Batch 3 | None | idx-1 adds a migration and changes `worker.py`, which 3c also changes. Start idx-1 from the `main` that has batch 3. |
| A | 4a and 4c | idx-1 | The rollout stays in `graph.py` and the title triage step. idx-1 adds a schema and a crawl loop. |
| B | 5a and 5b | idx-2a to idx-2d | Batch 5 adds two new modules and fixtures that nothing calls. The idx-2 pull requests do not wait for 5a and 5b to merge. |
| C | 6a to 6c | idx-3a to idx-3d | 6a maps every kind in `ADAPTERS` to board facts, including the idx-2 kinds. idx-3b and idx-3c merge after 6a and add their kinds to `board_facts` on rebase. idx-3a calls the screening graph in shadow and never edits it. idx-3d adds its own model step. |
| D | 7 | idx-4a to idx-4c | Block 7 replaces the screening graph, saves fact-step results once per posting version for every workspace, and moves idx-3a's shadow dry run onto the funnel. idx-4c filters candidates with `check` in `index_match.py` only. |
| E | 8a to 8d, then 9 | None | The index waits for screening cleanup. |
| F | None | idx-5, then idx-6 | Cutover and the cadence review. |

The AI workflow rollout retires 4b and 4d, because idx-5 deletes the code they tune. Its 3d keeps the discovery search budget unchanged, and its `discovery_run` target is the baseline idx-5 measures against.

Places where two prompts in one batch touch the same file:

| Batch | File | Who touches what |
|---|---|---|
| idx-2 | `server/rolewatch/boards/__init__.py` | idx-2c and idx-2d each add entries to `ADAPTERS`. Keep both. |
| idx-2 | `MIGRATIONS` | idx-2a, idx-2b, and idx-2d each add migration 14. Renumber in merge order. |
| idx-3 | `server/rolewatch/index_store.py` and `MIGRATIONS` | idx-3a adds embeddings, idx-3d adds merge records. Each adds its own functions and its own migration, numbered in merge order. |

## Merging a batch

1. Each prompt is its own pull request against `main`, from a branch named for the prompt, such as `index-1-foundation`. Titles start with the prompt's ID and a hyphen, such as `idx-2a - Harvest ATS boards from Common Crawl`.
2. Merge a batch in letter order. After each merge, the next pull request rebases onto `main` before it merges.
3. A batch is finished when every pull request in it is merged or closed.
4. Start the next number only after the batch is finished and its wave partner is merged.

## What every prompt assumes

1. Read [AGENTS.md](../../AGENTS.md), [the architecture](../ARCHITECTURE.md), and [AI workflows](../AI_WORKFLOWS.md) first. The prompt wins where it is more specific.
2. Find functions by name. Line numbers move while the AI workflow rollout runs in parallel.
3. **The AI workflow conventions apply to every new model or paid call.** A call to OpenAI, Exa, or Jev goes through `invoke_openai`, `exa_client.post`, or `jev.evaluate`. Every other paid provider gets one observed provider function of its own in the style of `invoke_openai`, added by the first prompt that uses it: the embedding provider (idx-3a), the SERP API and Adzuna (idx-2b), and Careerjet and Jooble (idx-4a). That function takes a required step name, reserves its worst-case cost, writes usage under its own ledger name with a daily limit, and hands each call to the observer, so `--max-usd`, replay, and the ledger apply. Each new call gets an entry in `ai_steps`, named parameters, an eval target under `server/rolewatch/evals/targets/`, a committed synthetic panel recording where its input can be synthetic, and the [impact gate](../AI_WORKFLOWS.md#76-impact-gate). [Conventions](../AI_WORKFLOWS.md#4-conventions-every-step-follows)
4. **Global work has its own ledger identity.** Crawling, harvesting, discovery, and enrichment belong to no user. idx-1 provisions one index workspace row in `rolewatch_control.workspaces` with the subject `rolewatch:index`. Every paid call in global work binds that workspace, so the existing per-provider ledger and daily limits apply without a second ledger.
5. **Writes to the index go through one module.** idx-1 creates `server/rolewatch/index_store.py`. Later prompts extend it and do not write index tables from elsewhere.
6. **Closures need a complete read.** A source read that failed, was partial, returned an empty listing where the last read had openings, or dropped more than the named threshold never closes openings. The last known state is preserved. This is the global form of the rule in [AGENTS.md](../../AGENTS.md).
7. **Aggregators are leads.** An aggregator's ad is never the opening. A public employment service is the publisher of an opening only when no employer posting exists. [Publishers and aggregators](../AI_WORKFLOWS.md#31-publishers-and-aggregators)
8. **Crawling is polite.** Identify the crawler in the `User-Agent` with a contact URL, honour robots.txt, cap concurrency per host, back off on 429 and 503, and never fetch behind a login. LinkedIn, Indeed, and Glassdoor are out of scope.
9. **One place maps sources to facts.** After 6a, every kind in `ADAPTERS` has a mapping in `board_facts`, and a unit test fails for a kind without one. A source kind added after 6a adds its mapping there, from the fields its adapter already saves in `raw`. Schema.org `JobPosting` data is parsed by the existing parser in `server/rolewatch/boards/career.py`, so idx-2d, idx-3b, and 6a share it. [Posting facts](../AI_WORKFLOWS.md#32-posting-facts)
10. **Leave section 8 of AI workflows alone.** It belongs to the AI workflow rollout. A prompt that changes a standing decision writes it into the section that owns it. idx-5 writes the standing description of the index.
11. Each prompt has a section named **Owner actions**. End the pull request description with a section of that name, and repeat it as the last thing in your final message. List every step the owner must take by hand, in order, under three headings: before merge, after merge, and at deploy. Start from the prompt's list, drop what you already did, and add what you found. Give exact inputs for each Model regression run, the directory each downloaded recording is committed to, every environment variable to set or remove on the API or the worker, every migration or backfill with its command, whether saved assessments re-version and what re-screening costs, and the rollback. Write "None" under a heading with no step. A step you could not do yourself is never reported as done.
12. Paid runs use evaluation keys, pass `--max-usd` at or below the cap in the table, and run on trusted code. Private data stays under `data/evals/`.
13. Stop and report when a stop condition in the prompt is met. Do not widen the scope to work around it.

## Decisions recorded

| Decision | Date | Detail |
|---|---|---|
| Coverage is global | 2026-12-07 | Every market and kind of work is crawled and measured the same way. |
| Licensed data is a benchmark | 2026-12-07 | A fresh licensed sample (TheirStack or Coresignal) measures coverage. It is not a source. |
| Crawl twice a day, then decide by measurement | 2026-12-07 | idx-6 compares spend with missed and late openings and recommends the cadence. |
| The discovery agent gets a real budget | 2026-12-07 | Not pegged to the cost of a user search. The owner sets the starting figure in idx-4a. |

## Open decisions for the owner

| Item | Needed before | Detail |
|---|---|---|
| Daily budget for the source discovery agent | idx-4a | Proposed start: \$50 a day, to be replaced by idx-6's numbers. |
| Remove per-user discovery at cutover | idx-5 | Recommended: remove it entirely, per the one-owner rule. The alternative is a smaller on-demand deep search. |
| Hosting | idx-2 | Recommended: Railway Postgres up to about 5 million live jobs, with raw payloads in object storage. |
| Show feed-only openings | idx-3c | Whether users see public employment-service openings with no employer posting. idx-3c assumes they are shown. |
| Licensed sample vendor | idx-2b | TheirStack or Coresignal, bought fresh for the bench. |
