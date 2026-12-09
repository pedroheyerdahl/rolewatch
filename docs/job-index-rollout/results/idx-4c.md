# idx-4c validation

**Rollout held.** A full reread of the restored index projects to $82.23, above the $35 available in one week at $5 a day. The manual sample also found at least three work options the description did not offer as separate arrangements, above the stop threshold of two in 100. [Rollout criteria](../idx-4c-index-facts.md)

## Cost and coverage

The restored copy held 79,836 open openings and 69,677 distinct reads. A seeded random sample of 100 distinct inputs ran the unchanged 6c single-call step with `openai:gpt-6-luna`. All 100 completed and cost $0.11801, or $0.001180 per read. Of that spend, $0.10280 paid for output tokens. Holding outputs constant, even removing all input charges would leave a $71.63 restored reread.

A separate production read-only snapshot on December 8 counted 291,370 open openings and 260,559 distinct inputs. At the sample rate, a full reread of that snapshot projects to $307.49, or 62 daily budgets rounded up. The snapshot includes the index rollout's initial population. It gives the reread size and does not establish a steady-state daily arrival rate.

| Source | Open | Flagged before | Flagged after 100 reads | Still unread |
| --- | ---: | ---: | ---: | ---: |
| AgileEngine | 52 | 52 | 52 | 52 |
| Ashby | 19,376 | 19,376 | 19,361 | 19,353 |
| Breezy | 232 | 232 | 232 | 232 |
| Codelitt | 6 | 6 | 6 | 6 |
| Greenhouse | 20,615 | 20,615 | 20,609 | 20,582 |
| Howdy | 14 | 14 | 14 | 14 |
| Lever | 4,101 | 4,101 | 4,099 | 4,099 |
| SmartRecruiters | 29,327 | 29,327 | 29,323 | 29,279 |
| Strider | 8 | 8 | 8 | 8 |
| Teamtailor | 3,496 | 3,496 | 3,496 | 3,492 |
| Workable | 2,609 | 2,609 | 2,608 | 2,606 |
| **Total** | **79,836** | **79,836 (100%)** | **79,808 (99.96%)** | **79,723** |

The 100 reads covered 113 openings with shared content and left 79,723 of 79,836 open postings unread (99.86%). They resolved mode and hiring area for 28 openings. The other 85 sampled openings still had an unknown work option after the read. The under-5% gate measures unread descriptions. Unresolved work options are tracked separately and remain visible to matching.

The sample returned 36 work options. Manual review found a remote option inferred from two work-from-home days and a temporary work-from-anywhere benefit. Two postings returned a separate onsite option from a temporary onsite onboarding period before the role became hybrid. A fourth posting returned a remote option from general language about where hybrid staff can work. These claims came from the existing 6c step.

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
