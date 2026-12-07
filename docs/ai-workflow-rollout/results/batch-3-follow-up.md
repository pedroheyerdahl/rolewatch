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
