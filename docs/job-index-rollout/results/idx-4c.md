# idx-4c validation

This change uses the existing 6c reader under `INDEX_FACTS_DAILY_USD`, with a proposed $5 a day. A full reread of the restored index projects to $82.23 at the sampled rate, above the $35 available in one week. The separate reader benchmark covers cost and extraction quality. [Rollout criteria](../idx-4c-index-facts.md)

## Cost and coverage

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

The separate benchmark compares lower-effort Luna with batch pricing, a short location read split out of 6c, and Jev. The target is about $0.0001 to $0.0002 per job at 100,000 new jobs a day. The chosen reader must preserve the location and remote-work facts.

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

The implementation keeps the full description. The 165 committed full-description evaluations replayed with zero changed cases.

### Exact boilerplate removal

A separate sample of 4,000 restored openings found seven repeated company-introduction paragraphs that describe the employer without stating hiring terms. Removing only exact matches would change 578 postings and remove 488,212 bytes, 2.35% of the sampled description text. Billing each removed byte as a full-priced input token gives a generous estimate of about $1.06 in input savings for the 69,677-read backlog.

On 30 affected postings, two full and two trimmed repeats per posting all completed. Trimming saved about 99 input tokens per affected read. Weighting the measured savings by how often the paragraphs appeared in the 4,000-opening sample projects to about $0.19 in input savings across the restored backlog. Both trimmed repeats omitted five primary-work passages, across four postings, that both full repeats returned. These included coordinating between account teams and cloud provisioning, and maintaining a recovery facility. The trim stays out of the implementation.

Other repeated paragraphs contain eligibility evidence. One recruitment-fraud notice requires in-person onboarding, and a repeated export-control notice states citizenship and authorization requirements. A filter based on repetition or section names would remove those facts.

## Benchmark Luna reasoning effort before changing it

In a paired spot check on 12 restored postings, Luna's default `medium` effort averaged 2,445 output tokens per read, including 1,539 reasoning tokens. Both `low` and `none` missed an explicit hiring restriction to Eastern or Central time zones.

Cache reads averaged 3,613 input tokens per posting for `medium`, 1,988 for `low`, and 2,186 for `none`. At those observed cache rates, the restored reread projected to $54.27 for `low` and $44.69 for `none`, both above the $35 weekly budget. These estimates reflect both reasoning effort and cache conditions.

Compare `medium`, `low`, and `none` on the 6c scorecard and a representative set of labeled index postings, with the full description, prompt, and schema fixed. Report missed and unsupported facts, with particular attention to work modes, hiring areas, and required time zones. Record input tokens read from and written to the cache, and split output tokens into reasoning and other output. Use the same expected production cache conditions to price each setting, then report cost per read and compare the projected reread cost with the rollout budget. [6c scorecard](../../ai-workflow-rollout/results/6c.md)

## Running the backlog

`python -m rolewatch.index_crawl facts-backlog` prints the number of distinct reads due and the estimated full cost before extraction. Run it from the server environment against the target database. Set `INDEX_FACTS_DAILY_USD=0` for a report without paid calls. A hosted worker requires an explicit daily budget. Before enabling it, confirm `ROLEWATCH_OPENAI_DAILY_CALL_LIMIT` leaves enough room for the shared screening and index calls.

The December 8 build instructions queue work with missing board facts ahead of complete board tags that the description can contradict. Until the current description has been read, index matching treats those board work options as provisional and leaves work mode and hiring area deferred. A new 6c digest invalidates prior reads for this purpose.
