# Job index rollout

This folder is temporary. It holds one prompt per block of work that moves Rolewatch from a search per user to one shared job index that every workspace screens against. Prompt 6 replaces this folder with standing sections in [the architecture](../ARCHITECTURE.md) and [AI workflows](../AI_WORKFLOWS.md), and prompt 8 deletes it.

Each prompt is self-contained and is handed to one agent as written. [Matching design](matching-design.md) explains how a workspace finds its jobs in the index, and prompts idx-3a, idx-4c, idx-5, and idx-6 build it.

## Goal

Run one or two crawls a day that come as close as possible to every job posted that day, and store the results cleaned and deduplicated in one database. Each workspace then only matches and screens against that index. Coverage is the priority, and it is global: no prompt scopes coverage to the markets or work that current users want.

The agent's job moves from finding jobs to finding sources. A source is a place that publishes jobs: an ATS board, an enterprise career site, a site with schema.org `JobPosting` markup, or a public employment-service feed. A deterministic crawler reads every known source on each crawl, so coverage compounds instead of being rediscovered on every run.

```text
sources ──► crawl ──► standard posting ──► dedup ──► facts and embedding ──► shared index
                                                                               │
           per workspace, as a standing query: brief ──► rank ──► check ──► cut ──► screening ──► inbox
```

The cut follows the boundary in [pipeline and boundaries](../AI_WORKFLOWS.md#3-pipeline-and-boundaries). Adapters, the standard posting, and the screening graph keep their contracts. Lead generation and verification become global. Decisions, assessments, and application history stay private to the workspace under row-level security.

## How the numbering works

Prompts carry an `idx-` prefix so they never collide with other rollouts. A number groups related work and gives the rough order. A letter is one prompt and one pull request. A prompt starts as soon as every prompt named in its **Starts after** row has merged, not when its whole number has. Only real dependencies are named: code or data the prompt needs.

```text
merged: idx-1 to idx-5, AI 6a and 6c

idx-5 shadow evidence, idx-4f ──────────┐
idx-4a, idx-4b, idx-4g ─► coverage gate ─┴─► idx-6 ─► idx-8
idx-4d ─► idx-7
```

idx-4d, idx-4e, and idx-4f run in parallel and start now. idx-4g is on the coverage path, because Workday alone fails the gate: idx-4e's paced crawl met Cloudflare challenges that pacing can't fix, so a free daily dataset becomes the Workday base. idx-4d lowers the cost of the location read, and idx-7 starts now and sets the crawl cadence and the index budgets from its result within days. idx-8 waits for the cutover, because the screening budget and the deferred matching items need live matching. idx-4f moved out of idx-6, because it is cheaper while the index is small, and idx-6 waits for it so matching never excludes on stale board facts. idx-6 needs idx-5's evidence and the [coverage gate](#coverage-gate), which source discovery (idx-4a) and long-tail sites (idx-4b) exist to pass. Work advances when it merges, never on a calendar. A prompt that needs evidence from production names the number of runs or cases it needs.

## Order

| Batch | Prompt | What it delivers | Class | Paid cap | Needs the owner |
|---|---|---|---|---|---|
| **idx-1** | [idx-1. Index foundation](idx-1-index-foundation.md) | Global schema, source registry seeded from workspaces, twice-daily crawl with existing adapters, closures on complete reads only, id and URL dedup | Neutral for users | \$0 | Migration |
| **idx-2** | [idx-2a. Registry harvest](idx-2a-registry-harvest.md) | ATS boards harvested from the Common Crawl URL index, validated and registered | Neutral for users | \$0 | Merge |
| | [idx-2b. Coverage bench](idx-2b-coverage-bench.md) | `index_coverage` target: recall against user finds, licensed sample, audit panel, capture and recapture, freshness, spend | Tooling | \$25 | Licensed sample, evaluation keys |
| | [idx-2c. More ATS adapters](idx-2c-ats-adapters.md) | Recruitee, Personio, BambooHR, JazzHR, Rippling, Pinpoint, and other public board feeds | Neutral for users | \$0 | Merge |
| | [idx-2d. Enterprise career sites](idx-2d-enterprise-sites.md) | Workday tenant discovery, iCIMS, SAP SuccessFactors, Oracle Recruiting Cloud and Taleo | Neutral for users | \$0, plus Railway Pro or a proxy if throttled | Fixed IP or proxy, merge |
| **idx-3** | [idx-3a. Relevance ranking and the matching bench](idx-3a-relevance-ranking.md) | One embedding per posting version, ranking engines compared, `index_match` target per cascade stage | Neutral for users | \$5 | Merge |
| | [idx-3b. Structured-data sites](idx-3b-structured-data-sites.md) | `JobPosting` JSON-LD crawled from sitemaps | Neutral for users | \$0 | Merge |
| | [idx-3c. Public employment services](idx-3c-employment-services.md) | National vacancy feeds with open or keyed APIs | Neutral for users | \$0 | API keys and terms per feed |
| | [idx-3d. Semantic dedup](idx-3d-semantic-dedup.md) | Field match, embedding similarity, model check on close pairs | Behavior-changing | \$5 | Merge |
| **idx-4** | [idx-4a. Source discovery agent](idx-4a-source-discovery.md) | Daily agent with a fixed budget that turns misses and aggregator results into registry sources | Behavior-changing | \$1.50 a day | Aggregator keys |
| | [idx-4b. Long-tail extractors](idx-4b-long-tail-extractors.md) | Model-written extractors for sites with no ATS and no markup, regenerated on drift | Behavior-changing | \$10 | Merge |
| | [idx-4c. Facts on the index](idx-4c-index-facts.md) | Location facts read once per posting version for every open opening, saved for every workspace | Neutral for users | \$15 a day | Set the daily budget |
| | [idx-4d. Cheaper location reads](idx-4d-cheaper-location-reads.md) | The same location facts for \$0.0001 or less a job, reserved close to real cost | Neutral for users | \$10 | [Rerun results](results/idx-4d.md) |
| | [idx-4e. Workday coverage](idx-4e-workday-coverage.md) | Workday openings held at the coverage bar through a continuous crawl | Neutral for users | \$0 | Merge |
| | [idx-4f. Board facts in the posting version](idx-4f-board-facts-in-version.md) | A changed fact-setting board field makes a new version | Neutral for users | Re-reads under the daily budget | Approve the re-read |
| | [idx-4g. Workday daily dataset](idx-4g-workday-daily-dataset.md) | Stapply's free daily Workday file finds and refreshes postings; our reads verify closures and fill gaps; a rerunnable `workday_feed` bench | Neutral for users | \$0 | Import scope and storage from a dry run, merge |
| **idx-5** | [idx-5. Match cascade in shadow](idx-5-match-cascade.md) | Rank and check index candidates in a free dry run next to discovery, judged on strong positives | Behavior-changing, shadow only | Query embeddings only | Merge |
| **idx-6** | [idx-6. Cutover](idx-6-cutover.md) | The index is the only source for runs; per-user discovery removed | Behavior-changing | \$20 | Gate decision |
| **idx-7** | [idx-7. Cadence and index budgets](idx-7-cadence-and-spend.md) | Measured decision on crawl frequency and the discovery and facts budgets | Tooling | \$10 | Decide cadence and budgets |
| **idx-8** | [idx-8. Screening budget and matching review](idx-8-matching-review.md) | Measured screening budget per first run and the deferred matching items; folder deleted | Tooling | \$10 | Decide the screening budget and deferred items |

## Running alongside the AI workflow rollout

The AI workflow rollout has finished and its folder is deleted. The block names below (6a, 6c, 7) are the pull requests that built the shared facts record.

Both rollouts share one record of posting facts, defined in [AI workflows](../AI_WORKFLOWS.md#32-posting-facts). Board facts are computed from each version's saved `raw` by `board_facts` from 6a. Description facts are extracted by 6c's step and saved once per posting version in 6c's table. The index reads the location group (work options) for every open opening. Screening reads the other groups once per version on first use, and reads location itself only when the index has not. Matching applies the same `check` function screening uses. No index prompt defines a second shape for the same facts or a second extractor.

The two rollouts run independently. Neither waits for the other's batches. This is the only link between them:

| Job index prompt | Needs from the AI workflow rollout | Why |
|---|---|---|
| idx-4c | AI 6a and 6c for development, idx-4a before merge | It calls `board_facts` and 6c's extraction and saved-facts functions. Paid reads use idx-4a's daily budget ledger. |

idx-5's shadow only ranks and checks, for free, so it does not depend on the screening route. Inbox yield, title triage, and screening cost on index candidates are measured during idx-6's reversible live rollout.

One link runs the other way and needs no waiting. A source kind added to `ADAPTERS` adds its own `board_facts` mapping, because 6a's test fails on a kind without one. 6c owns the saved-facts table, so block 7 and idx-4c each read and write it without waiting for the other.

When pull requests from both rollouts are open at once, whichever merges second rebases. Nothing else orders them.

The AI workflow rollout retires 4b and 4d, because idx-6 deletes the code they tune. Its 3d keeps the discovery search budget unchanged, and its `discovery_run` target is the baseline idx-6 measures against.

Places where two prompts that may be open at once touch the same file:

| Prompts | File | Who touches what |
|---|---|---|
| idx-3a and idx-4 | `server/rolewatch/index_store.py`, `index_crawl.py`, and `MIGRATIONS` | Each adds its own functions and its own migration, numbered in merge order. idx-3a writes embeddings after a version is saved. idx-4c reads facts after the crawl and its source coverage scorecard finish. |
| idx-3a and idx-4 | `server/rolewatch/ai_steps.py` and the digest file | idx-3a, idx-4a, idx-4b, and idx-4c each add steps. Keep every entry and regenerate the digests. |

## Merging

1. Each prompt is its own pull request against `main`, from a branch named for the prompt, such as `index-1-foundation`. Titles start with the prompt's ID and a hyphen, such as `idx-2a - Harvest ATS boards from Common Crawl`.
2. Follow the dependencies in each prompt. Merge idx-4a before idx-4c so both use the shared daily budget. If another pull request lands first, sync with `main` and renumber the migration.

## Coverage gate

Per-user search finds openings at companies nobody listed in advance, because it searches the open web for each brief. The index must do at least as well before it replaces that search. The first scorecard, on 2026-12-08, read the index mid-crawl and counted a match in any state: 65% of what per-user search found in 30 days (about 90% on Greenhouse and Ashby, 5% on Workday) and 1.3% of a worldwide licensed sample. Scored on 2026-12-09 after a full crawl, with idx-4a's rule that the opening must have been open when per-user search found it, the same 2,707 finds scored 29% (Greenhouse 46%, Ashby 30%, Workday 1.8%), and 1,212 of the misses were `not_open_when_found`. The index was about one day old, so many finds predate it; the figure rises as the index ages toward the 30-day window. 98% of the licensed misses were at employers the index had never read. The gap is finding companies, so idx-4a is the coverage priority.

The 2026-12-09 forensics checked every one of those finds against the index. 1,126 of the misses were already in the index: 918 were found more than a day before the index's first crawl (2026-12-07 21:12 UTC), and 208 were found again after it but scored at their first find. About 140 closed before their board was first read. Workday sites the index never read were 537. The rest were boards source discovery registered from the misses about 26 hours after the find (73) and about 40 at boards the index did not know. Scored on finds since the first crawl, at each opening's latest find, the same data gives 74% (Greenhouse 97%, Ashby 94%, Workday 31%).

1. **After every boards crawl** the worker stores a `user_finds` scorecard. The boards run ends in hours every slot, since sites that read each posting's page (iCIMS, Oracle, Taleo, JSON-LD sites, Teamtailor, Breezy) and Workday roll in runs of their own. It counts only finds since the index's first crawl, because the index cannot hold what closed before it existed, and scores each opening at its latest find. A find from before 2026-12-09 22:58 UTC whose board the index registered only after it does not count either: until then a found board joined the index only when source discovery or a migration caught up, often a day later. Since then a verified find registers its board at once, and those finds leave the 30-day window by 2027-01-09. `python -m rolewatch.evals.targets.index_coverage --gate` checks the latest scorecard against the bar and names what failed. The scheduled task "Weekly job index coverage gate" reports it to the owner, with the latest Adzuna audit and the employers behind the largest misses. The licensed sample is refreshed when vendor credits allow.
2. **Per-user search is not replaced until the index matches or beats it.** [idx-6](idx-6-cutover.md) owns the figures: its coverage gate reads the latest scorecard, and its yield gate compares what each path puts in the inbox. Until both gates hold, per-user search keeps running in production as it is today.
3. **At the cutover.** The idx-6 pull request removes per-user search, and with it the `user_finds` sample and `--gate`, so the owner decides on the last figures in its gate table. After it merges, the weekly Adzuna audit and the licensed sample track coverage, the audit's misses feed source discovery, and the weekly gate task is retired.

## What every prompt assumes

1. Read [AGENTS.md](../../AGENTS.md), [the architecture](../ARCHITECTURE.md), and [AI workflows](../AI_WORKFLOWS.md) first. The prompt wins where it is more specific.
2. Find functions by name. Line numbers move while the AI workflow rollout runs in parallel.
3. **The AI workflow conventions apply to every new model or paid call.** A call to OpenAI, Exa, or Jev goes through `invoke_openai`, `exa_client.post`, or `jev.evaluate`. Every other paid provider gets one observed provider function of its own in the style of `invoke_openai`, added by the first prompt that uses it: the embedding provider (idx-3a), the SERP API and Adzuna (idx-2b), and Careerjet and Jooble (idx-4a). That function takes a required step name, reserves its worst-case cost, writes usage under its own ledger name with a daily limit, and hands each call to the observer, so `--max-usd`, replay, and the ledger apply. Each new call gets an entry in `ai_steps`, named parameters, an eval target under `server/rolewatch/evals/targets/`, a committed synthetic panel recording where its input can be synthetic, and the [impact gate](../AI_WORKFLOWS.md#76-impact-gate). [Conventions](../AI_WORKFLOWS.md#4-conventions-every-step-follows)
4. **Global work has its own ledger identity.** Crawling, harvesting, discovery, and enrichment belong to no user. idx-1 provisions one index workspace row in `rolewatch_control.workspaces` with the subject `rolewatch:index`. Every paid call in global work binds that workspace, so the existing per-provider ledger and daily limits apply without a second ledger.
5. **Writes to the index go through one module.** idx-1 creates `server/rolewatch/index_store.py`. Later prompts extend it and do not write index tables from elsewhere.
6. **Closures need a complete read.** A source read that failed, was partial, returned an empty listing where the last read had openings, or dropped more than the named threshold never closes openings. The last known state is preserved. This is the global form of the rule in [AGENTS.md](../../AGENTS.md).
7. **Aggregators are leads.** An aggregator's ad is never the opening. A public employment service is the publisher of an opening only when no employer posting exists. [Publishers and aggregators](../AI_WORKFLOWS.md#31-publishers-and-aggregators)
8. **Crawling is polite.** Identify the crawler in the `User-Agent` with a contact URL, honour robots.txt, cap concurrency per host, back off on 429 and 503, and never fetch behind a login. LinkedIn, Indeed, and Glassdoor are out of scope.
9. **One place maps sources to facts.** After 6a, every kind in `ADAPTERS` has a mapping in `board_facts`, and a unit test fails for a kind without one. A source kind added after 6a adds its mapping there, from the fields its adapter already saves in `raw`. A prompt that says to map into `source_facts` maps into `board_facts` instead once block 7 has merged, because block 7 deletes `source_facts`. Schema.org `JobPosting` data is parsed by the existing parser in `server/rolewatch/boards/career.py`, so idx-2d, idx-3b, and 6a share it. [Posting facts](../AI_WORKFLOWS.md#32-posting-facts)
10. **Write standing decisions where they belong.** A prompt that changes a standing decision writes it into the section that owns it. idx-6 writes the standing description of the index.
11. Each prompt has a section named **Owner actions**. End the pull request description with a section of that name, and repeat it as the last thing in your final message. List every step the owner must take by hand, in order, under three headings: before merge, after merge, and at deploy. Start from the prompt's list, drop what you already did, and add what you found. Give exact inputs for each Model regression run, the directory each downloaded recording is committed to, every environment variable to set or remove on the API or the worker, every migration or backfill with its command, whether saved assessments re-version and what re-screening costs, and the rollback. Write "None" under a heading with no step. A step you could not do yourself is never reported as done.
12. Paid runs use evaluation keys, pass `--max-usd` at or below the cap in the table, and run on trusted code. Private data stays under `data/evals/`.
13. Stop and report when a stop condition in the prompt is met. Do not widen the scope to work around it.

## Decisions recorded

| Decision | Date | Detail |
|---|---|---|
| Coverage is global | 2026-12-07 | Every market and kind of work is crawled and measured the same way. |
| Licensed data is a benchmark | 2026-12-07 | A fresh licensed sample (TheirStack or Coresignal) measures coverage. It is not a source. |
| Crawl twice a day, then decide by measurement | 2026-12-07 | idx-7 compares spend with missed and late openings and recommends the cadence. |
| The discovery agent gets a real budget | 2026-12-07 | Not pegged to the cost of a user search. The owner sets the starting figure in idx-4a. |
| Cheapest, most excluding checks first | 2026-12-08 | Matching and screening apply free checks on facts before any paid step, and AI comes last. Matching ranks first for free, then checks ranked pages in code. [Matching design](matching-design.md#stages-and-their-contracts) |
| Unknown facts never exclude | 2026-12-08 | An opening with an unstated or unread fact stays in the cascade and reaches the inbox flagged for review. Only a stated conflict excludes. |
| Only real dependencies block a prompt | 2026-12-08 | idx-4a, idx-4b, and idx-4c no longer wait for idx-3, and idx-5 no longer waits for AI block 7. A prompt starts when what it names under Starts after has merged. |
| Coverage is a standing weekly gate | 2026-12-08 | Per-user search stays until the index matches or beats it. [Coverage gate](#coverage-gate) |
| Coverage gate reads the latest scorecard on finds since the index existed | 2026-12-09 | No four-week streak. Finds from before the first crawl never count. [Coverage gate](#coverage-gate) |
| Finds of boards the index registered after the find don't count, until find-time registration (2026-12-09 22:58 UTC) | 2026-12-10 | Pedro's call. Scored on finds since the first crawl, this leaves 395 of 645 finds. [Coverage gate](#coverage-gate) |
| Remaining national employment feeds dropped | 2026-12-08 | idx-3c shipped Sweden and Wallonia. The other national feeds add little against their keys and terms, and are not built. |
| Workday comes from a daily open dataset | 2026-12-09 | Workday's 429s are Cloudflare challenges, so pacing can't read 5,000+ sites. Stapply's CC0 daily file contained 67% of users' Workday finds; the index held 1.8%, measured under the found-time window. The file finds and refreshes postings. A row dropping out only triggers a check by our own reads, never a closure. Our reads also fill what the file lacks. Unlike licensed data, it is a source. Location tags it derives are ignored. [idx-4g](idx-4g-workday-daily-dataset.md) |
| Matching is a cascade over the index | 2026-12-08 | idx-3a's top-300 ranking reached 16% recall of applied openings, so the per-user step became rank, check, cut, and screen, with facts read once at index time. [Matching design](matching-design.md) |

## Open decisions for the owner

| Item | Needed before | Detail |
|---|---|---|
| Daily budget for the source discovery agent | idx-4a | Decided 2026-12-09: \$1.50 a day to start (about \$45 a month), replacing the \$50 set on 2026-12-07. Revisit with the idx-4a coverage measurement and idx-7's numbers. |
| Index storage strategy | Revisit 2026-12-29 | Pinned 2026-12-08: coverage is not capped to save disk. On 2026-12-08 the database was 2.7 GB on a 20 GB Railway Pro volume. An opening costs about 6.8 KB on disk, or about 4 KB once PR 369's leaner posting storage is live, and closed openings are kept. At the starting \$1.50 a day, source discovery adds roughly 100 sources and 3k openings a day, about 12 MB, which the disk holds for years. At \$50 a day it could add about 3,500 sources and 105k openings a day, about 0.4 GB, which would fill the disk in about six weeks. Options: drop the stored text of openings closed past a retention window and keep their compact facts and IDs; move posting bodies to another storage type, such as object storage; or grow the volume (Pro resizes live up to 1 TB at \$0.15 per GB-month). |
| Remove per-user discovery at cutover | idx-6 | Recommended: remove it entirely, per the one-owner rule. The alternative is a smaller on-demand deep search. |
| Hosting | idx-2 | Recommended: Railway Postgres up to about 5 million live jobs, with raw payloads in object storage. |
| Show feed-only openings | idx-3c | Whether users see public employment-service openings with no employer posting. idx-3c assumes they are shown. |
| Screening budget per first run | idx-5 | `MATCH_CANDIDATES`. Set to 2,000 after the December 11 recall check over 2.1M openings (about 86% at 2,000 against 82% at 1,000), at most about \$2.16 for a first run. 1,000 would cost at most \$1.08. |
| Daily budget for description facts on the index | idx-4c | `INDEX_FACTS_DAILY_USD`. Set to \$15 a day on 2026-12-09, to be replaced by idx-7's numbers after idx-4d. |
| Licensed sample vendor | idx-2b | Decided 2026-12-08: TheirStack, 7,600 jobs bought for the first scorecard. |
| Audit panel in local languages | idx-2b follow-up | Decided 2026-12-08: no paid SerpApi plan. The audit runs on Adzuna for every country and family once its keys and daily limit are set, plus SerpApi's free monthly searches with local-language family names. It tracks the wider market and feeds idx-4a; the cutover gate does not depend on it. |
