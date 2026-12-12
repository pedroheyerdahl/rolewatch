# Matching design

This document is the design behind prompts idx-3a, idx-4c, idx-5, and idx-6. It answers one question: once the shared crawl holds every job, how does Rolewatch find every job that is relevant to one workspace, and at what cost? idx-6 moved the parts that stay true into [AI workflows](../AI_WORKFLOWS.md) (sections 3, 5.2 to 5.4, 5.11 and 5.12) and [the architecture](../ARCHITECTURE.md). Those sections are the standing decisions; this document keeps the measurements and reasoning behind them.

## The problem the first attempt exposed

The paused idx-3a draft ranked the 79,832 open openings in the index by embedding similarity to the Search Brief and cut at the top 300. Of the 80 openings the owner applied to that the index holds, 16% made the cut. Filtering location and remote work before ranking raised that to 26% at 300 and 53% at 1,000, and 90% needed about 4,300 candidates.

The ranking was not the main fault. For a remote-only brief from Brazil, the filter cut the pool from 80,000 to 38,000 and stopped there, because 26,500 of them leave the work mode or the hiring area undetermined by board fields. (The two pool counts that follow come from different cuts of the same snapshot and are not the difference of each other. idx-4c and idx-5 recompute them with one definition.) Treating that unknown as a conflict shrank the pool to about 13,100 and raised recall to 53% at 300, 69% at 600, and 89% at 1,000. That is an optimistic bound on what known facts would give, because reading those postings will show some of them are open to a Brazil resident and enlarge the pool. The missing piece is a fact about each posting, not a better similarity score, and a fact about a posting is the same for every user.

| Candidates kept | Ranking only | Board facts filter | Facts known (estimate) |
|---|---|---|---|
| 300 | 16% | 26% | up to 53% |
| 600 | 28% | 44% | up to 69% |
| 1,000 | 40% | 53% | up to 89% |

The sample is 80 applied openings from one workspace, so each figure carries roughly ten points of uncertainty either way. The positives also came from today's search, which already filters by location in its queries, so they favour the openings that search can find. idx-5 widens the positive set before any figure gates a decision.

## The shape of the answer

Finding every relevant job is a retrieve-then-screen problem, which search and recommender systems solve with a cascade: each stage is cheaper per item than the next and passes on fewer items, so the expensive stages only see what the cheap ones could not rule out. Job matching at scale follows the same pattern, with a recall-oriented retrieval layer that picks a small set from all jobs and a costlier second pass over that set. [Learning to Retrieve for Job Matching](https://arxiv.org/abs/2402.13435)

So the per-user process is a second, narrower search followed by detailed screening, with two changes from a plain search. First, the expensive reading of each posting moves to the index, where it happens once per posting version for every workspace, and the per-user part only applies settings to facts that were already read. Second, a workspace's search is a standing query: every run evaluates the same free stages over the whole index, and only openings that newly enter the workspace's candidate set reach a paid step, which is how saved-search alerts work in search engines. [Prospective search](https://en.wikipedia.org/wiki/Prospective_search)

```text
                     once per posting version, shared by every workspace
crawl ─► dedup ─► board facts ─► description facts where mode or hiring area is undetermined ─► embedding ─► index
                                                                                                  │
          per workspace on every run; only new candidates reach screening                         │
brief ─► location keys ─► relevance ranking ─► check on saved facts, in pages ─► cut to the screening budget ─► screening funnel ─► inbox
```

## Stages and their contracts

Every stage before screening is free at query time. The order inside that free part follows the owner's rule, cheapest and most excluding first, and the only stages that cost money per workspace come after every free stage has run.

| Stage | Runs | Input | Output | Cost | Owner |
|---|---|---|---|---|---|
| Crawl and change detection | Each crawl slot | Registry sources | New posting versions, by content digest | Requests | idx-1 to idx-4b |
| Dedup | Each new opening | Openings | One opening per job | Rare model call | idx-3d |
| Board facts | When needed | A version's saved `raw` | `PostingFacts` from fields | Free | AI 6a |
| Description facts | Hourly and as each batch completes, for open versions without a current read | Title and description | `PostingFacts` from prose, quotes checked in code | One Batch location read per distinct input, shared | AI 6c, called by idx-4c |
| Location keys | Each facts scan, for read versions without current keys | Board facts, the location read, and any detail read | The searches `check`'s location rules keep the version for | Free | idx-6 follow-up |
| Embedding | Each new version | Title and description start | One vector | Fractions of a cent, shared | idx-3a |
| Relevance ranking | Each run | Brief and the pool | Openings ordered by similarity | One brief embedding | idx-3a, idx-5 |
| Check | Each run, in ranked pages | Saved facts and settings | Excluded with evidence, or continue with unknowns | Free | AI 5a, called by idx-5 |
| Screening budget cut | Each run | Ranked openings that continue | The `MATCH_CANDIDATES` best-ranked; only those not yet screened go on | Free | idx-5 |
| Screening funnel | Each candidate | Posting, settings, profile | Visible with unknowns, or excluded with evidence | About \$0.001 per candidate | AI block 7 |

Three choices in that table carry the design.

**Description facts are read on their own hourly schedule, not after crawls.** Versions with missing board facts go first, followed by versions with board tags the description could contradict. The index and screening share the saved location read for the same description input and location-step digest. Screening reads the other description facts under a separate step digest. Openings a search ranked and checked without a location read go ahead of both groups, most recently demanded first, so the reads follow what searches put near the cut. A daily budget caps reads, newest first within each priority group. A version past the cap or still awaiting a Batch result stays `unread`. A read can leave a work mode or hiring area `unstated` when the posting omits it.

**Location keys leave out ruled-out openings before the ranking, and `check` still runs in code on ranked pages.** The first production shadow ranked the whole open index and checked pages until the cut was full. With location facts unread for most openings, `check` kept nearly every ranked opening, so the cut filled with relevant jobs in other countries. Once those facts are read, `check` excludes about nine of every ten ranked openings for a remote-only search, so filling the cut means ranking and checking ten times the candidates on every run. So the index's facts scan saves, once per posting version, the searches its location facts keep it for: one key per set of allowed work modes and residence, computed by running `check` itself, with one key standing for every country the facts never name. Matching leaves out an opening only when its current keys hold none of the search's keys, before computing any similarity. A version with no read, or with keys from an older board reader, location read, or rule set, has no current keys and is always kept, and `check` stays the authority on every page. A unit test proves the keys keep exactly the searches the location rules keep. The keys read the same facts as the page `check`, including screening's detail read when one exists. Keys can't go stale by construction: each scan records its snapshot horizon, and matching sets aside the keys of any posting with a location or detail read saved by a transaction at or after that horizon, including a read the scan could not see yet. Those postings are kept until the next scan recomputes their keys from the new read. Each scan registers before it reads, and only the last scan to register may publish, so an older scan's keys never replace keys computed from newer reads. Shadow audits run `check` on every open labeled opening, including those the keys left out, so they still count toward recall.

**Ranking reads only as deep as the cut needs.** Sorting the whole embedded pool on every run grew with the index and passed a minute once it held 747,000 embeddings. An HNSW index returns each query vector's nearest texts among the openings the location keys keep, in distance order. The best N openings by least distance to any vector are among each vector's N nearest, so a pass of depth N settles the first N places in the same order as a full sort, up to the index's approximation. Matching checks those pages and reads a deeper pass only while the cut still needs candidates. Openings without an embedding are checked only after ranking has read the whole embedded pool. Openings whose saved facts confirm the search (the location rules pass with nothing left unknown) rank as if 0.14 closer in cosine similarity. The December 10 forensics found 155 of 203 strong positives confirmed against about 15% of the kept pool, which is mostly on-site jobs elsewhere whose location is still unread or unplaced. After the Workday import doubled the index, the December 11 check over 2.1M openings found 0.14 the best lift: recall at 1,000 rose from 141 (at 0.07) to 159 of 193. A larger lift ranks confirmed but distant openings into the cut. Confirmed openings rank ahead of equally close open ones, never in place of them.

**The cut is the same on every run, and only new candidates cost money.** The cut keeps the `MATCH_CANDIDATES` best-ranked openings that `check` lets continue, over the whole open index, on the first run and on every run after it. Candidates the workspace already screened keep their assessment, so a repeat run screens only the openings that entered the set since: new postings that outrank older ones, and older ones that rose after a brief change. Ranking only a delta with a top-N would screen whatever arrived that day, relevant or not, and a saved score floor would break as soon as a rank-based fusion such as RRF is adopted, because a fused score depends on the pool it was computed over. Re-running the free stages costs only database time, which the latency gate watches. Openings the workspace has already decided never return.

Uncertain openings stay visible. The match step never treats `unstated` or `unread` as a conflict, and screening shows each unknown under Things to confirm, as [evidence decides exclusions](../AI_WORKFLOWS.md#23-evidence-decides-exclusions) requires. Only a stated conflict that `check` evaluates excludes an opening.

## Relevance ranking

Dense retrieval on the brief's target work is the baseline, because it is already built and measured. idx-3a tests two additions against it on the same positives, and each stays only if it passes its gate.

- **Lexical leg.** Postgres full-text search with the `simple` configuration over the title and the description start, queried with the brief's titles and skills, fused with the dense ranking by reciprocal rank fusion with k of 60. Exact terms such as a tool name or an acronym are where dense retrieval is weakest, and fusion needs no score calibration between the two lists. [Hybrid search in Postgres](https://neon.com/guides/hybrid-search-postgres-bm25-vector-rrf)
- **One query vector per target title.** A brief that names two kinds of work, such as data engineering and AI engineering, averages them in one vector. Scoring each opening by its best match over one vector per title keeps both.

Learning to rank from applies and dismissals is deferred. In the December 1 snapshot, 99% of assessments came from one workspace, which is too little to train a ranker that generalizes. idx-8 reports whether the labels have reached the threshold in its build and recommends whether to start one.

## Evaluation per stage

Each stage is measured by the positives it loses, so a recall loss can always be traced to the stage that caused it. The `index_match` target from idx-3a reports, per case and overall:

- **Recall at each stage boundary.** The share of positives still present after ranking at depths 5, 10, 50, 300, 600, 1,000, 2,000, and 5,000, after `check`, and after the cut, with a Wilson 95% interval.
- **Pool size and precision.** Openings entering and leaving each stage, and the share of the cut's candidates that screening leaves visible.
- **Cost and latency.** Paid dollars per run split by stage, and p50 and p95 match latency.

A positive for the idx-5 gate is an open opening the workspace applied to, restored,
explicitly saved, or hand-labeled. Dismissed openings form a separate comparison.
Coverage is measured by idx-2b's `index_coverage`.

The gates are recorded before the measurement that applies them:

| Gate | Where | Passes when |
|---|---|---|
| Lexical leg | idx-3a | Fused recall at 1,000 is at least 3 points above dense alone, with no loss at 300 |
| Per-title vectors | idx-3a | The same rule against the single brief vector |
| Description read coverage | idx-4c | Under 5% of open postings lack a saved read for the current description and step digests within the daily budget |
| No wrong drops | idx-5 | Every positive `check` drops is explained by a stated fact that the person's current settings exclude. A drop that traces to a wrong fact stops the prompt |
| Recall at the cut | idx-5 | At least 90% on at least 200 positives from at least 5 workspaces. This shows where losses happen |
| End-to-end recall | idx-6 | At least 90% of strong positives reach the inbox visible, on at least 200 positives from at least 5 workspaces |
| Title triage on index traffic | idx-6 | Kept only if it drops no positive and saves more screening spend than it costs |
| Total spend | idx-6 | Index spend (source discovery, description facts, embeddings) plus workspace spend over the same period at the observed run volume is at most today's discovery spend, or the owner accepts the difference |
| Cost | idx-6 | At the smallest `MATCH_CANDIDATES` that meets the recall gate, a first run costs less than \$1.50 and a repeat run less than today's median search |

## Cost per search

Today a full search costs about \$0.60, with a range of \$0.33 to \$1.89 across recorded runs. The screening funnel costs about \$0.00108 per candidate.

| Item | Estimate | Paid by |
|---|---|---|
| First run at `MATCH_CANDIDATES` of 2,000 | At most about \$2.16, less where title triage or cached facts end a candidate without a model call | The workspace |
| Repeat run | Only openings that newly enter the candidate set, expected in the tens, so cents | The workspace |
| Description facts on the current backlog | About \$4 for a workplace-only read, more for 6c's full read; 6c's scorecard gives the cost per version | The index |
| Description facts on new versions | Cost per version times new versions per day, capped by the background share of `INFERENCE_DAILY_USD` | The index |
| Embeddings | Under a cent per thousand versions | The index |

A weekly schedule pays the first-run cost once and cents after it, against \$0.60 for every run today. The repeat-run figure is an estimate until idx-6 measures screening traffic.

## What this changes in the plan

- **idx-3a** becomes the relevance stage and the `index_match` bench, with no filter and no inbox wiring. The draft's embeddings, provider function, and CLI carry over. Its location columns and shadow wiring do not.
- **idx-4c** becomes facts on the index: board facts and 6c's extraction on new versions, saved once for every workspace.
- **idx-5** is new: the match cascade in shadow, reusing the draft's shadow comparison.
- **idx-6**, the cutover, and **idx-7**, the cadence and spend review, were idx-5 and idx-6. Their gates count runs and positives instead of weeks.
- In the AI workflow rollout, 6c adds the saved-facts table and its read and write functions, and block 7 uses that table instead of adding it. That keeps idx-4c's only dependency on the AI rollout at 6a and 6c.

## Deferred, with the condition that brings each back

| Item | Comes back when |
|---|---|
| Extraction gated by workspace interest, not by unread facts | Index facts spend reaches the background share of `INFERENCE_DAILY_USD` on most days, so the backlog grows |
| Application facts at index time | idx-5 shows positives dropped at screening by an authorization question the form states |
| Learned re-ranking | Labeled applies and dismissals reach 500 from at least 10 workspaces |
| Matching only new openings, percolated against every saved query as they land | Re-running each workspace's free stages over the whole index exceeds `MATCH_P95_SECONDS` even with the location keys |
