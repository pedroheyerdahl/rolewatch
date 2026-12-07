# Batch 3 follow-up

## Screening impact

Luna ran on the same 35 panel cases and 46 challenge cases at each revision with a shared reply cache. Inputs and expectations matched by case. Four transport failures in the first challenge baseline were completed from the shared cache on retry. Estimated evaluation spend including three fresh paired draws of the two borderline cases was about $0.058.

| Revision | Panel false drops / missed conflicts | Challenge false drops / missed conflicts | Panel model calls and cost | Challenge model calls and cost |
|---|---:|---:|---:|---:|
| Before [#303](https://github.com/pedroheyerdahl/rolewatch/pull/303), `7704d804` | 0 / 1 | 0 / 2 | 38 · $0.02195 | 55 · $0.03180 |
| After #303, `ba3a2915` | 0 / 1 | 0 / 2 | 39 · $0.02198 | 55 · $0.03180 |
| After [#306](https://github.com/pedroheyerdahl/rolewatch/pull/306), `0b064189` | 0 / 0 | 0 / 2 | 39 · $0.02198 | 55 · $0.03180 |
| After [#304](https://github.com/pedroheyerdahl/rolewatch/pull/304), `1be6f51b` | 0 / 0 | 0 / 2 | 39 · $0.02198 | 55 · $0.03180 |

- #303 added one remote-option confirmation on the panel with no paired quality gain. The committed recording still misses `hybrid-only-with-office-days`. The shared-cache run and all three fresh paired draws correctly excluded it on both revisions, so the miss remains sensitive to the assessment reply.
- #306 corrected `structured-applicant-country` on the panel and in all three fresh paired draws. It changed no other scored decision, recommendation, or profile question on these cases.
- #304 changed no scored decision, recommendation, profile question, or model call on either synthetic panel. It merged without changing the screening policy version. #303 and #306 each changed that version. A full search queues up to 100 visible jobs that still carry an older policy version.

These synthetic scorecards measure case decisions and model costs. The shared cache makes wall-clock comparisons unsuitable for the live latency gate. Keep later screening changes with their paired evidence before the Batch 5 freeze, or land them after Batch 5.

## Private evaluation data

`screening-reviewed-24`, `title-triage`, and `discovery-planner` were copied and verified in the primary checkout’s ignored `data/evals/` directory. `screening-sample` was rebuilt from the original local restore with the same sampler, archive, seed, and time window. The aggregate counts match the original 600 traffic cases and 170 quality cases across 116 employers. Keep the sample closed until Batch 5.

The original `page-reader` and `preferred-selection` directories and their reply cache were in a removed worktree. The local database restore and both synthetic recordings survived. Recover the original files from a backup if available. A new capture requires a new review of the references because the saved pages and confirmed labels from the original capture are missing.

## PR #312 remote hiring geography

Luna ran on main (`769d241d`) and the corrected branch (`4ccdaa80`) with a shared reply cache for each dataset. All planned cases completed. The reviewed set used live Exa research when the cache was populated. The panel and challenge set used synthetic postings and skipped web research.

| Dataset | Cases per arm | Main false drops / missed conflicts | Branch false drops / missed conflicts | Main / branch calls | Main / branch provider cost |
|---|---:|---:|---:|---:|---:|
| Synthetic panel | 35 | 0 / 1 | 0 / 1 | 38 / 38 | $0.02284 / $0.02284 |
| Synthetic challenge | 58 | 0 / 3 | 0 / 1 | 69 / 70 | $0.04211 / $0.04214 |
| Private reviewed set | 24 | 5 / 2 | 5 / 2 | 37 / 37 | $0.11967 / $0.11967 |

- `remote-us-label-conflict` and `remote-country-label-list-conflict` changed from visible to excluded. Their deciding evidence was respectively `Remote US` and `United States, Remote`.
- `remote-us-label-twin` stayed visible. The description offered fully remote work from Brazil. With the conflicting US label, the branch kept the location rating unknown on this draw. All six twins stayed visible in both arms.
- Main already passed the four exclusion cases backed by a description restriction, an advertised hybrid arrangement, or structured applicant countries. They provide regression coverage. The paired panel still missed `tiered-usd-pay` (pay). The paired challenge still missed `timezone-physical-team-hours-conflict` (location).
- The first candidate, `4052738a`, added a false drop by treating `United States - Remote` as a hiring restriction. After the correction, both arms kept the case visible with location eligibility unknown and made the same two research calls. Neither of the two previously observed location-label false drops was fixed. The corrected pair had zero changed decisions, recommendations, or profile questions. The case-level scorecards remain with the private reviewed set.

Each corrected arm made ten Exa calls across six postings. No previously unknown location was resolved by research. Exa cost $0.070 per arm at recorded rates, or $0.00292 per reviewed posting and $0.01167 per researched posting. The corrected branch reused the live replies from main. The branch leaves the query construction unchanged. The first candidate had skipped two calls by excluding the dash-labeled case early.

The fresh challenge recording completed all 58 cases. All new pairs passed and replay reproduced every result. The fresh recording and main rerun using the same replies both missed `timezone-physical-range-conflict` and `timezone-physical-team-hours-conflict`. Total estimated evaluation spend, including the stopped first candidate run and the fresh recording, was $0.222 of the $2 cap.

The policy version changes. Each full search can re-screen up to 100 visible automatic assessments that carry an older policy. At the reviewed-set cost of about $0.005 per posting, 100 such rechecks would cost approximately $0.50 in provider usage. The estimate uses 24 reviewed examples and actual cost depends on the share of openings that need research.
