# idx-4c validation

Index location reads use the 6c work-options group with `gpt-6-luna` at medium effort through OpenAI Batch. The deploy proposal is `INDEX_FACTS_DAILY_USD=15`. Screening reuses the location read and saves the remaining description facts on first use.

## Reader benchmark

The benchmark covered 314 postings. It used 55 cases with human references, 200 random production openings for cost, and 59 openings enriched for location and time-zone evidence. The table excludes screening's later read for other facts.

| Reader | Cost per job | Missed / unsupported modes (of 109) | Missed or wrong / unsupported hiring areas (of 42) | Missed time-zone ranges (of 7) |
| --- | ---: | ---: | ---: | ---: |
| Full 6c, Luna medium, standard pricing | $0.001128 | 9 / 18 | 7 / 4 | 4 |
| Location only, Luna medium, Batch pricing | $0.000128 | 10 / 14 | 7 / 5 | 4 |
| Location only, Luna low, Batch pricing | $0.000116 | 13 / 21 | 11 / 5 | 5 |
| Location only, Luna without reasoning, Batch pricing | $0.000100 | 8 / 39 | 3 / 7 | 5 |
| Jev only | $0.000174 | 11 / 43 | 28 / 1 | 7 |

At 100,000 jobs a day, the selected read costs about $13 at the sampled rate. At that rate, the 69,677-read restored backlog projects to $8.92 and the 260,559-read production snapshot to $33.35. The benchmark ran the half-price flex tier and used equivalent Batch pricing. Flex returned capacity-related 429s. Production uses Batch and counts queued postings as unread until grounded results are saved. The maximum reservation covers uncached input and the completion cap, including reasoning. The realized daily throughput also depends on how quickly batches settle and release the unused hold. [OpenAI Batch guide](https://developers.openai.com/api/docs/guides/batch)

Like-for-like, the $113 to $13 a day is two changes. Full 6c at medium is $0.001128 a read at standard pricing and $0.000564 on Batch, so Batch alone halves it. Splitting the location group out takes $0.000564 to $0.000128, about 4.4 times less. With the same prompt, schema and grounding the production location read now runs, a rerun on 259 of the benchmark postings (the [location benchmark](../../DEVELOPMENT.md), corrected labels) found 13 missed and 3 to 8 wrong of 76 distinct labeled work options across three runs, and cost $0.000349 a read at standard pricing on a cold prompt cache ($0.000114 on a warm one), about $0.000175 on Batch or $17 a day at 100,000 jobs on a cold cache. The prompt has grown since the benchmark and its roughly 2,000 input tokens per read are mostly uncached.

The new prompt asks for named time-zone endpoints and code converts the quoted names to offsets. It also requires a role-specific offer of a work mode and retains the distinction between offices and hiring areas. Country normalization now recognizes Brasil. Keep the unquoted worldwide wording, `#LI-Remote`, and the other missed posting phrases as recall cases.

Before lowering the output cap, the targeted synchronous check recovered all seven labeled time-zone ranges and returned no work option on the seven company-policy and office cases selected from the benchmark disagreements. The separate live Batch rerun returned all 67 replies. It recovered six of the seven ranges and left one explicit Central or Eastern range unquoted. It returned no work option on six of the seven company-policy and office cases. In the remaining case it retained a hybrid option from flexible-work wording and left the hiring area unknown.

The final location cap is 2,048 output tokens. The 942 medium-effort benchmark reads averaged 196 output tokens, with a median of 112, a 99th percentile of 1,291, and a maximum of 1,993. The cap cuts the worst-case Batch hold by $0.000512 per request, from $0.001382 to $0.000870 on the smoke-test posting. All 14 targeted cases returned complete replies in a fresh synchronous check at the lower cap. That check recovered all seven labeled ranges and repeated the flexible-work overclaim in one of the seven company-policy and office cases. Code now scans every zone in the quoted evidence, including slash-separated abbreviations and full names.

Across all four refreshed panels, the longest new location reply used 529 tokens and none was cut off. The paired screening, challenge, and incident panels reused the unchanged requests' replies and retained every prior outcome and screening feature. The paired 6c panel retained 17 work-option misses and zero unsupported options out of 108 references. The worldwide wording failed on different repeats, so the live 6c comparison still rejects on new challenge misses. Replaying the prior replies through the new grounding code changed zero cases across the four panels.

The re-recorded 6c scorecard completed all 165 cases through the two-read route and replayed with zero changed cases. On that panel, work-option misses rose from 8 to 17 out of 108 references, and wrong work options fell from 3 to 0. The added misses were instances of the known unquoted worldwide-work sentence. The new Brazil alias recovered the three readings of Brasil. The live index smoke test submitted one public fixture to Batch under a $0.004 cap. It held $0.001381625 at submission, reported the description as unread while pending, then settled $0.0001018 and saved the quoted UTC−8 to UTC−6 range.

A restored copy upgraded from migration 26 to 27 on the final branch. The zero-budget backlog command reported 69,677 distinct location reads due across 79,836 open postings and $0 spent. The upstream screening migration needed a longer statement timeout on this copy to move profiles out of 55,864 assessment inputs. The idx-4c migration ran with the standard timeout.

## Full-reader baseline and restored coverage

The restored copy held 79,836 open openings and 69,677 distinct reads. A seeded random sample of 100 distinct inputs ran the unchanged 6c single-call step with `openai:gpt-6-luna`. All 100 completed and cost $0.11801, or $0.001180 per read. Of that spend, $0.10280 paid for output tokens. Holding outputs constant, even removing all input charges would leave a $71.63 restored reread.

A separate production read-only snapshot on December 8 counted 291,370 open openings and 260,559 distinct inputs. At the sample rate, a full reread of that snapshot projects to $307.49, or 62 daily budgets rounded up. The snapshot includes the index rollout's initial population. It gives the reread size and does not establish a steady-state daily arrival rate.

| Source | Open postings | Unread after the sample | Silent among read |
| --- | ---: | ---: | ---: |
| AgileEngine | 52 | 52 (100.00%) | No reads |
| Ashby | 19,376 | 19,353 (99.88%) | 17/23 (73.91%) |
| Breezy | 232 | 232 (100.00%) | No reads |
| Codelitt | 6 | 6 (100.00%) | No reads |
| Greenhouse | 20,615 | 20,582 (99.84%) | 29/33 (87.88%) |
| Howdy | 14 | 14 (100.00%) | No reads |
| Lever | 4,101 | 4,099 (99.95%) | 1/2 (50.00%) |
| SmartRecruiters | 29,327 | 29,279 (99.84%) | 48/48 (100.00%) |
| Strider | 8 | 8 (100.00%) | No reads |
| Teamtailor | 3,496 | 3,492 (99.89%) | 4/4 (100.00%) |
| Workable | 2,609 | 2,606 (99.89%) | 1/3 (33.33%) |
| **Total** | 79,836 | 79,723 (99.86%) | 100/113 (88.50%) |

All 79,836 openings were unread before the sample. The 100 distinct reads covered 113 openings with shared content. Combining those reads with the board data resolved work mode and hiring area for 28 openings. The gate is under 5% unread. A silent description counts as read and remains eligible for matching when the relevant facts are unknown.

### 6c follow-up

The sample returned 36 work options. Manual review found three unsupported options above the stop threshold of two in 100 reads. One was a remote option inferred from two work-from-home days and a temporary work-from-anywhere benefit. Two were separate onsite options inferred from temporary onsite onboarding before the roles became hybrid. A fourth posting returned a remote option from general language about where hybrid staff can work. Keep these cases in the reader benchmark.

## Input comparison

Both arms of the 6c incident scorecard completed 55 cases with three independent repeats. The shorter input kept the title, sentences with location, work-mode, or hiring terms, and one neighboring sentence on either side.

| Measure | Full description | Selected sentences |
| --- | ---: | ---: |
| Missed reference facts | 28/198 | 63/198 |
| Incorrect facts | 14/198 | 9/198 |
| Missed work options | 19/111 | 27/111 |
| Missed language requirements | 0/18 | 12/18 |
| Missed primary work statements | 0/24 | 6/24 |
| Cost per read | $0.000215 | $0.000189 |

The implementation keeps the full description. All 165 baseline recordings replayed with zero changed cases.

### Exact boilerplate removal

A separate sample of 4,000 restored openings found seven repeated company-introduction paragraphs that describe the employer without stating hiring terms. Removing only exact matches would change 578 postings and remove 488,212 bytes, 2.35% of the sampled description text. Billing each removed byte as a full-priced input token gives a generous estimate of about $1.06 in input savings for the 69,677-read backlog.

On 30 affected postings, two full and two trimmed repeats per posting all completed. Trimming saved about 99 input tokens per affected read. Weighting the measured savings by how often the paragraphs appeared in the 4,000-opening sample projects to about $0.19 in input savings across the restored backlog. Both trimmed repeats omitted five primary-work passages, across four postings, that both full repeats returned. These included coordinating between account teams and cloud provisioning, and maintaining a recovery facility. The trim stays out of the implementation.

Other repeated paragraphs contain eligibility evidence. One recruitment-fraud notice requires in-person onboarding, and a repeated export-control notice states citizenship and authorization requirements. A filter based on repetition or section names would remove those facts.

## Benchmark Luna reasoning effort before changing it

In a paired spot check on 12 restored postings, Luna's default `medium` effort averaged 2,445 output tokens per read, including 1,539 reasoning tokens. Both `low` and `none` missed an explicit hiring restriction to Eastern or Central time zones.

Cache reads averaged 3,613 input tokens per posting for `medium`, 1,988 for `low`, and 2,186 for `none`. At those observed cache rates, the restored reread projected to $54.27 for `low` and $44.69 for `none`, both above the $35 weekly budget. These estimates reflect both reasoning effort and cache conditions.

Compare `medium`, `low`, and `none` on the 6c scorecard and a representative set of labeled index postings, with the full description, prompt, and schema fixed. Report missed and unsupported facts, with particular attention to work modes, hiring areas, and required time zones. Record input tokens read from and written to the cache, and split output tokens into reasoning and other output. Use the same expected production cache conditions to price each setting, then report cost per read and compare the projected reread cost with the rollout budget. [6c scorecard](https://github.com/pedroheyerdahl/rolewatch/blob/8b842797a0c745e6bb2670507da4e3657894bffd/docs/ai-workflow-rollout/results/6c.md)

## Running the backlog

`python -m rolewatch.index_crawl facts-backlog` prints the number of distinct location reads due and the estimated full cost before submission. The worker collects finished batches on later passes. Run it from the server environment against the target database. Set `INDEX_FACTS_DAILY_USD=0` for a report without paid calls. With a positive budget the worker key needs Files and Batches access. A hosted worker requires an explicit daily budget. Index Batch requests are metered separately from the shared OpenAI call allowance for screening.

The December 8 build instructions queue work with missing board facts ahead of complete board tags that the description can contradict. Until the current description has been read, index matching treats those board work options as provisional and leaves work mode and hiring area deferred. A new 6c digest invalidates prior reads for this purpose.
