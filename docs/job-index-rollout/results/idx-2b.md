# idx-2b. Coverage bench: production scorecard

Scored 2026-12-08 at about 22:00 UTC against the production index (259,087 openings) through the read-only SQL gateway, with the target's own lookup (identity keys, then employer, title and place). The 05:00 UTC crawl was still running, so about 2,000 Greenhouse boards and 133 Workday sites had not been read in that run. Samples are private, under `data/evals/coverage-2026-12-08/`. An earlier run against a restored backup, with a larger licensed sample and a Google Jobs audit, is in #334.

The Adzuna panel was built before two audit changes in #363: it took each cell's newest ads, and it matched a neighbourhood where Adzuna gives one in place of the town. Both lower its match rate.

## Recall

| Sample | References | Found | Recall | Employer in the index | Found when it was |
|---|---:|---:|---:|---:|---:|
| `user_finds` (per-user discovery, last 30 days) | 2,707 | 1,762 | 65.1% | 2,091 | 1,758 |
| `licensed` (TheirStack, 140 per posted day, Dec 1 to 7, worldwide) | 919 | 12 | 1.3% | 19 | 9 |
| `audit` (Adzuna lead match rate, 19 countries × 8 families, 10 per cell) | 1,283 | 11 | 0.9% | 57 | 11 |

`user_finds` by source kind: Ashby 696/798, Greenhouse 636/689, Lever 138/215, SmartRecruiters 139/185, Teamtailor 49/55, Workday 32/650, web 55/91.

The Adzuna row is a match rate against aggregator listings, not recall against employer postings. All 12 licensed and 11 Adzuna matches were open in the index. Of the 1,762 user finds, 1,754 were open and 8 closed, so open-only recall is 64.8%.

Capture-recapture: no country or family cell had an overlap between two samples, so no total can be estimated yet.

## Refresh, 2026-12-09

The numbers above were read mid-crawl and count a match in any state. The scorecard the worker stored at 10:19 UTC on 2026-12-09, after a full crawl and with idx-4a's rule that the opening must have been open when per-user search found it, scored the same 2,707 `user_finds` at 796 found (29.4%), with 1,212 misses marked `not_open_when_found`. By source kind: Greenhouse 319/689, Ashby 239/798, Lever 94/215, SmartRecruiters 62/185, Teamtailor 21/55, web 41/91, Workday 12/650. The index was about a day old, so finds from earlier in the 30-day window predate it. Read the trend over weeks, not this figure.

## Recall by country and family

Top countries by references (user finds / licensed / Adzuna). "unknown" is a user find whose location names no country.

| Country | User finds | Licensed | Adzuna |
|---|---:|---:|---:|
| unknown | 775/1,088 | - | - |
| US | 217/505 | 7/489 | 0/76 |
| BR | 278/348 | 0/23 | 0/56 |
| IN | 45/110 | 1/38 | 2/79 |
| FR | 46/55 | 0/45 | 1/60 |
| GB | 29/45 | 0/42 | 0/76 |
| CA | 29/44 | 0/30 | 4/79 |
| DE | 27/35 | 0/42 | 0/77 |
| SG | 23/26 | 1/2 | 2/74 |
| JP | 7/12 | 0/53 | - |

Adzuna by family: software engineer 3/184, accountant 3/180, sales representative 2/184, teacher 2/173, customer service 1/170, marketing manager 0/182, registered nurse 0/107, warehouse operative 0/103. User finds and licensed references carry no family.

## What it means

- The index finds what per-user search finds on the ATS boards it reads (87 to 92% on Ashby and Greenhouse). Workday is the gap: 5% of the Workday openings users found, because most Workday reads fail on rate limits or, before #363, on listing rows without a link.
- Against the wider market it holds very little. Up to 98% of licensed references come from employers the index has not seen: an upper bound, since employers are matched on the exact lower-cased name and a variant counts as unseen. This points to missing employers more than missing postings. When the employer is in the index, 9 of 19 licensed references are found. That is idx-4a's input (source discovery).
- Licensed references are mostly LinkedIn and employer-site links (814 of 919 are not on a known ATS), and Adzuna's are aggregator listings, many from recruitment agencies, matched only on employer, title and place. An agency's name can differ from the hiring employer, so an unmatched Adzuna listing does not show that its employer is missing. Verify employer postings before drawing that conclusion.

## Freshness (first seen minus published, last 30 days)

| Source kind | Openings | Median hours | p90 hours |
|---|---:|---:|---:|
| Greenhouse | 1,977 | 4.8 | 11.6 |
| SmartRecruiters | 520 | 3.2 | 9.9 |
| Workday | 380 | 21.5 | 21.7 |
| Ashby | 324 | 4.9 | 11.9 |
| Teamtailor | 69 | 5.1 | 11.9 |

## Spend

- TheirStack: 980 credits for the licensed sample (1,768 left).
- Adzuna: 152 calls, free developer tier.
- SerpApi: not used, to keep the free plan's monthly searches (122 left). Its audit half is unmeasured.
- Lookups and freshness: read-only queries, no provider cost.

## Not done

- The scheduled weekly audit in production needs `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` and `ROLEWATCH_ADZUNA_DAILY_CALL_LIMIT` on the worker.
- No `user_finds` scorecard is stored yet. The worker writes one when a crawl completes, and none has completed since the bench merged.
