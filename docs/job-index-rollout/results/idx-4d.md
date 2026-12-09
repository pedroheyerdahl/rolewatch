# idx-4d location-read benchmark

The isolated hiring-area edit passed the corrected panel at Standard rates with identical Responses bodies. The implementation uses that request on both routes and holds Batch spend against the provider’s exact input count. The live Batch repeats are the separate cost check.

## Corrected labels and baseline

Pedro's rulings classify `enr:40132` and `enr:38413` as hybrid with no hiring area, and `enr:42457` and `enr:42464` as remote with no hiring area. The panel contains 259 postings and 79 labeled options. Three labels changed. The fourth already agreed with the ruling. [Label rulings](https://github.com/pedroheyerdahl/rolewatch/pull/399#issuecomment-7556202417)

The three corrected labels mark the mode as stated. The panel builder reads the supporting quotes from character spans in the private, version-pinned postings.

All 98 saved runs were rescored with the original model replies and the existing work-option matcher. This includes the unavailable GPT-4.1 nano attempt, which had no replies to score. The model was not called for the rescore. The 12 main-family runs (`main`, `main-instrumented`, `baseline-direct`, and `disable-only`) span **14–19 missed and 4–9 wrong**. The comparison counts the full work option, including the mode, hiring area, and residence time zone. Failed historical replies are excluded from fact counts and shown in the completion denominator. Each new repeat must complete all 259 reads. [Benchmark instructions](../../DEVELOPMENT.md)

| Run | Completed / 259 | Labeled | Missed | Wrong | Office country as hiring area, ruled pair | Avg. input | Avg. cached | Avg. written | Avg. output | Avg. reasoning | Standard / read | Batch / read |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| main-1 | 259 | 79 | 17 | 7 | 0 | 2066.7 | 1863.9 | 196.0 | 188.8 | – | \$0.00013824 | \$0.00006912 |
| main-2 | 258 | 78 | 14 | 6 | 0 | 2066.7 | 1158.8 | 901.0 | 182.1 | – | \$0.00021595 | \$0.00010798 |
| main-3 | 258 | 78 | 17 | 6 | 0 | 2066.7 | 1055.5 | 1004.4 | 182.4 | – | \$0.00022796 | \$0.00011398 |
| main-instrumented-1 | 258 | 78 | 14 | 6 | 0 | 2066.7 | 2059.8 | 0.0 | 185.0 | 138.0 | \$0.00011377 | \$0.00005689 |
| main-instrumented-2 | 259 | 79 | 14 | 9 | 0 | 2066.7 | 2059.8 | 0.0 | 185.0 | 142.1 | \$0.00011379 | \$0.00005689 |
| main-instrumented-3 | 259 | 79 | 14 | 4 | 0 | 2066.7 | 2059.8 | 0.0 | 186.3 | 144.6 | \$0.00011442 | \$0.00005721 |
| baseline-direct-1 | 258 | 79 | 16 | 7 | 0 | 2004.7 | 17.3 | 1977.0 | 200.2 | 159.2 | \$0.00034845 | \$0.00017422 |
| baseline-direct-2 | 259 | 79 | 18 | 7 | 0 | 2004.7 | 17.3 | 1977.0 | 207.7 | 165.1 | \$0.00035221 | \$0.00017610 |
| baseline-direct-3 | 259 | 79 | 19 | 5 | 0 | 2004.7 | 17.3 | 1977.0 | 206.1 | 164.9 | \$0.00035138 | \$0.00017569 |
| disable-only-1 | 258 | 78 | 15 | 8 | 0 | 2004.7 | 0.0 | 0.0 | 218.3 | 175.2 | \$0.00030960 | \$0.00015480 |
| disable-only-2 | 259 | 79 | 19 | 8 | 0 | 2004.7 | 0.0 | 0.0 | 203.6 | 162.0 | \$0.00030227 | \$0.00015113 |
| disable-only-3 | 259 | 79 | 18 | 8 | 0 | 2004.7 | 0.0 | 0.0 | 200.2 | 157.5 | \$0.00030057 | \$0.00015028 |
| responses-schema-low-1 | 259 | 79 | 15 | 6 | 2 | 2233.7 | 1042.8 | 12.2 | 98.3 | 58.1 | \$0.00017898 | \$0.00008949 |
| responses-schema-low-2 | 259 | 79 | 16 | 7 | 2 | 2233.7 | 1038.7 | 16.3 | 98.6 | 59.3 | \$0.00017962 | \$0.00008981 |
| responses-schema-low-3 | 259 | 79 | 13 | 5 | 0 | 2233.7 | 1038.7 | 16.3 | 99.9 | 60.1 | \$0.00018022 | \$0.00009011 |
| responses-policy-schema-low-1 | 259 | 79 | 11 | 9 | 1 | 2251.7 | 1060.6 | 12.4 | 97.0 | 56.4 | \$0.00017853 | \$0.00008926 |
| responses-policy-schema-low-2 | 259 | 79 | 11 | 15 | 1 | 2251.7 | 1056.4 | 16.6 | 105.4 | 64.5 | \$0.00018321 | \$0.00009161 |
| responses-policy-schema-low-3 | 259 | 79 | 12 | 13 | 2 | 2251.7 | 1064.7 | 8.3 | 103.0 | 61.5 | \$0.00018107 | \$0.00009054 |
| responses-tight-schema-low-1 | 259 | 79 | 17 | 7 | 0 | 2268.7 | 1077.4 | 12.6 | 82.7 | 40.8 | \$0.00017158 | \$0.00008579 |
| responses-tight-schema-low-2 | 259 | 79 | 11 | 9 | 0 | 2268.7 | 1073.2 | 16.8 | 85.2 | 42.5 | \$0.00017329 | \$0.00008665 |
| responses-tight-schema-low-3 | 259 | 79 | 20 | 12 | 0 | 2268.7 | 1081.6 | 8.4 | 82.9 | 39.8 | \$0.00017118 | \$0.00008559 |

The Batch column for these historical runs applies 50% of Standard rates to measured usage. `main` and `main-instrumented` are synchronous repeats. `baseline-direct` sends the production Batch request shape at Standard rates with dedicated cache keys. `disable-only` adds explicit cache mode without a breakpoint to that request. Main's synchronous repeats with whole-posting cache hits do not represent the cost of a first read.

## Isolated arm definition

The rerun uses `responses-schema-low` with only the `hiring_area` field description from `responses-tight-schema-low`. The system text is exactly `description_facts.LOCATION_PROMPT` at `39fb7e01b`. This revision also supplies `WorkOptionReading` and `description_facts.ground`. The Responses input starts with that text in a developer message using an explicit breakpoint. The user message holds the unchanged title/description JSON. The request uses GPT-6 Luna, low reasoning effort, a 1,280-token output cap, explicit cache mode, `store: false`, and disabled input truncation. Each repeat sends all 259 reads through Batch at `/v1/responses`, with a separate cache routing key.

The strict `DescriptionLocation` schema has a `work_options` array built from the `EvidenceFirst` item model. The item fields have the order below. Field types and bounds are those of `WorkOptionReading` on main. The table gives the original evidence-first field descriptions.

| Field | Description |
| --- | --- |
| `quote` | One verbatim, contiguous description passage. Include adjacent sentences or location label lines if they supply a field. Leave the list empty without an explicit arrangement. |
| `mode` | Work arrangement of this hire, or actual operating practice adopted for all hires (e.g. We operate on a hybrid work model), regardless of heading. Company options, policies, branding, other teams, pay and scope of responsibilities do not state how this job is worked. Hybrid days in the office and remotely are one mode. |
| `hiring_area` | Country or region the role can be worked from, including a country attached to a remote location label. Copy each exactly. Return the posting's worldwide phrase if stated. Do not carry an area's words over from another mode, an office or company address, pay, or existing workers. |
| `worksites` | Names of actual offices/cities this mode is tied to. Copy only from the evidence. |
| `zone_words` | Copy the zone name or both endpoints if the hire must live there, including a Time Zone field beside the work location. Never use working hours or overlap to infer residence. |
| `attendance` | Exact words giving attendance, office days, or working-hours overlap for this mode. |

The isolated arm is `responses-schema-low-tight-area`. It replaces only `hiring_area` with a description already used in the historical bundled arm after observing the office-as-area errors on this panel. The rerun isolates that edit on the same cases.

> Use null unless the passage states where this hire can live or work remotely. A country describing a hybrid or onsite office belongs only to worksites. Only a separate residence or hiring condition can restrict that option's hiring area. A country in a remote job location label gives the remote hiring area. Copy the place or exact worldwide phrase. Respect which option each place applies to.

The historical `responses-policy-schema-low` changed the company-practice wording in the system prompt and removed benefits and perks from `PAY_HEADINGS`. The historical `responses-tight-schema-low` also changed the mode and hiring-area field descriptions. The isolated rerun retains the main prompt, the original evidence-first mode description, and main's grounding rules. [Review of the original comparison](https://github.com/pedroheyerdahl/rolewatch/pull/399#issuecomment-7556014059)

<details>
<summary>All historical runs with corrected labels</summary>

Each entry gives missed/wrong work options in run order. GPT-4.1 nano was unavailable to the evaluation key, so it has no scored run.

| Arm | Run 1 | Run 2 | Run 3 |
| --- | ---: | ---: | ---: |
| `base-prefix-low` | 18/7 | 13/4 | 20/7 |
| `base-prefix-none` | 14/9 | 14/8 | – |
| `baseline-direct` | 16/7 | 18/7 | 19/5 |
| `cap` | 12/6 | 15/6 | – |
| `disable-only` | 15/8 | 19/8 | 18/8 |
| `evidence-none` | 25/9 | 25/9 | – |
| `evidence-prefix` | 19/6 | 18/5 | – |
| `evidence-prefix-low` | 21/8 | 18/7 | – |
| `evidence-prefix-medium` | 23/6 | 22/7 | – |
| `main` | 17/7 | 14/6 | 17/6 |
| `main-instrumented` | 14/6 | 14/9 | 14/4 |
| `nano-41` | – | – | – |
| `nano-low` | 16/29 | 8/27 | – |
| `nano-min` | 24/30 | 26/33 | – |
| `policy-schema-low` | 12/11 | 11/8 | – |
| `prefix` | 17/8 | 15/8 | – |
| `quiet-low` | 21/12 | 21/12 | – |
| `quiet-none` | 14/12 | 17/15 | – |
| `quiet-prefix` | 18/11 | 18/12 | – |
| `refined-low` | 12/10 | 12/7 | 18/9 |
| `refined-none` | 13/12 | 11/10 | 13/14 |
| `responses-base-prefix-low` | 13/8 | 12/5 | 14/8 |
| `responses-base-prefix-none` | 14/12 | 17/11 | 17/9 |
| `responses-policy-schema-low` | 11/9 | 11/15 | 12/13 |
| `responses-policy-schema-none` | 18/14 | 16/16 | – |
| `responses-quiet-low` | 23/9 | 17/10 | – |
| `responses-quiet-none` | 24/12 | 23/12 | – |
| `responses-quiet-prefix` | 24/15 | 24/15 | – |
| `responses-refined-low` | 12/7 | 18/11 | 17/9 |
| `responses-refined-none` | 11/10 | 13/8 | 10/7 |
| `responses-schema-low` | 15/6 | 16/7 | 13/5 |
| `responses-schema-none` | 17/7 | 18/11 | – |
| `responses-scope-none` | 18/8 | 17/13 | – |
| `responses-tight-schema-low` | 17/7 | 11/9 | 20/12 |
| `schema-low` | 18/9 | 18/6 | 11/6 |
| `schema-none` | 15/7 | 15/12 | – |
| `scope-none` | 16/14 | 16/12 | – |
| `scope-prefix` | 15/5 | 19/6 | – |
| `scope-prefix-low` | 15/9 | 14/7 | – |
| `short-low` | 13/12 | 9/11 | – |
| `short-none` | 17/14 | 16/14 | – |
| `short-prefix` | 13/20 | 11/17 | – |

</details>

## Isolated rerun results

The three Batch jobs were still processing their tail when the completed count stopped moving for five minutes. The same request bodies then ran at Standard rates using independent cache routing keys. All 777 reads finished. Office-as-hiring-area errors stayed at zero across the panel, and the runs stayed at or below the main-family error ranges. The two unsupported remote areas on other cases came from time-zone labels. Both conditions remain visible in the scorecard.

| Standard run | Complete | Missed | Wrong | Office as hiring area | Avg. input | Avg. cached | Avg. written | Avg. output | Avg. reasoning | Standard / read | Projected Batch / read |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 259 | 17 | 8 | 0 | 2251.7 | 1027.4 | 45.6 | 94.0 | 53.4 | \$0.00018085 | \$0.00009042 |
| 2 | 259 | 16 | 7 | 0 | 2251.7 | 1052.3 | 20.7 | 97.3 | 56.3 | \$0.00017961 | \$0.00008980 |
| 3 | 259 | 12 | 9 | 0 | 2251.7 | 1060.6 | 12.4 | 102.8 | 62.9 | \$0.00018145 | \$0.00009073 |

The provider returned `gpt-6-luna` for every repeat. It did not report a more specific snapshot identifier. All counts matched preflight. The Batch jobs and Standard repeats are independent samples. The cost projection uses the observed Standard cache usage and Batch's 50% price.

## Live Batch cache check

All 36 synthetic Chat Completions reads finished. Each arm used 12 distinct posting suffixes. The breakpoint in the third arm came immediately after the shared system block.

| Chat Completions Batch arm | Cache hits / 12 | Writes / 12 | Avg. input | Avg. cached | Avg. written | Avg. output | Avg. reasoning |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Implicit, short shared prefix | 0 | 12 | 1,675 | 0 | 1,672 | 161.2 | 98.2 |
| Explicit, no breakpoint | 0 | 0 | 1,675 | 0 | 0 | 150.0 | 87.0 |
| Explicit, cacheable system block | 11 | 1 | 2,180 | 1,220.1 | 110.9 | 163.6 | 100.7 |

Every hit read 1,331 cached tokens. The single write stored 1,331 tokens and left the changing suffix at the uncached input rate. Chat Completions Batch honored both settings. This 36-request test does not establish the cache hit rate of a production-sized batch. [OpenAI cache controls](https://developers.openai.com/api/docs/guides/prompt-caching)

A separate 18-request Responses batch finished all reads. Its six implicit requests wrote cache tokens, its six explicit requests without a breakpoint wrote none, and five of six requests with the shared breakpoint hit the cache. All 18 requests reported exactly the input count returned before submission.

The production collector replayed the six breakpoint results from that Batch file in a disposable PostgreSQL database. It saved all six location facts, recorded \$0.00054965 in spend, and released the entire hold.

## Screening checks

The refreshed synthetic recordings cover 35 screening cases, 66 screening challenge cases, and 177 screening incident runs. The main screening error counts were 1, 0, and 0 in those panels and stayed at 1, 0, and 0. The 165-run description facts panel improved from 16 to 1 missed work option and rose from 0 to 6 wrong. All six came from two cases with an in-office company statement and an explicitly remote board listing. The candidate read the company statement as onsite. The screening results agreed with main. The Brazil listing stayed plausible and the Mexico listing stayed excluded.

The paired owner decision set used the same 515 frozen cases for both arms. Main and the candidate each kept **65 of 95** good openings, removed **131 of 318** bad openings, and correctly flagged **28 of 102**. Outcomes matched across all 422 comparable cases. The remaining 93 cases were unavailable on main, mostly because their application forms could not be read. The candidate did not run those unpaired cases.

## Deployment and reservations

The location request builder is shared by synchronous screening, evaluations, and the index's `/v1/responses` Batch endpoint. Migration 34 stores the endpoint on pending batches so a Chat Completions batch submitted before the upgrade can still recover and settle. The batch ledger reserves counted input at the applicable cache-write rate plus the full 1,280-token output cap. The mean hold on the rerun panel was about \$0.000461 per request. A \$15 budget could hold about 32,600 requests at that mean, compared with 12,936 reads in the first production batch. When a batch settles, the same ledger transaction saves its facts, records its cost, and releases its hold. The free input count includes the prompt, its schema, and provider framing. If the provider omits cache-write usage, settlement prices the non-cached input at the write rate.

The worker validates the shared request with one free count before sizing the batch. If the count endpoint rejects an individual posting, the worker logs it and continues counting other jobs. The rejected posting stays due.

At 13:45 São Paulo time on December 9, the production worker's active location digest had **12,906 already-read inputs** among **501,257 distinct open inputs**. Their reread projects to **\$1.17**. The **488,351 unread inputs** project to **\$44.11** of backlog cost. Both estimates use about \$0.00009032 per read, the mean projected Batch price from the three Standard repeats. An active old-digest batch had 11,121 more inputs pending. Refresh the saved-input count before deploy if that batch has settled.

Before deploy, confirm the worker's existing OpenAI key can use Responses and the free input-count endpoint. Keep the configured daily budget. Let the active legacy batch settle before measuring the final reread count. For rollback, let any Responses batch settle before reverting the reader in a forward deployment that keeps migration 34.
