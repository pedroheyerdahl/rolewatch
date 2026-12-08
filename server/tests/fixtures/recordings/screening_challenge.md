## Evaluation for screening

Revision `dbc0806161a107e095f18c1badce81c9aaa57e11` · record · screening · `tests/fixtures/screening_challenge.json` (screening-challenge-v3)

Splits challenge · pricing 2026-12-06 · budget `{'max_usd': 5.0, 'max_calls': 400}`
Models `{'application_requirements': ['openai:gpt-6-luna'], 'description_facts': ['openai:gpt-6-luna'], 'preference_confirmation': ['openai:gpt-6-luna'], 'qualification_confirmation': ['openai:gpt-6-luna'], 'requirement_confirmation': ['openai:gpt-6-luna'], 'research_facts': ['openai:gpt-6-luna'], 'screening_fit': ['openai:gpt-6-luna']}` · overrides `{}`
Impact thresholds `{'primary_gain_per_100': 1, 'cost_gain_fraction': 0.1, 'p95_gain_fraction': 0.1, 'overall_p95_ratio': 1.1, 'retained_p95_ratio': 1.1}`

Attempted 66/66 · completed 66 · comparable 66

Coverage statuses `{'ok': 66}`

Primary errors 0/66 · secondary errors 7/66
Independent groups 33

Production cost $0.026190 · $0.000397 per item · $0.396821 per 1,000 items
Evaluation spend $0.026190 from 116 live calls · unreported live cost up to $0.000000

| Provider or step | Calls | Cost | Cost basis | p50 ms | p95 ms |
| --- | ---: | ---: | --- | ---: | ---: |
| openai | 116 | $0.026190 | usage estimate | — | — |
| `description_facts` | 66 | $0.012667 |  | 2,677 | 4,773 |
| `preference_confirmation` | 5 | $0.000414 |  | 1,549 | 2,575 |
| `screening_fit` | 45 | $0.013109 |  | 3,792 | 6,459 |

| Item path | Items | p50 ms | p95 ms |
| --- | ---: | ---: | ---: |
| all completed items | 66 | 6,230 | 10,391 |
| description_facts | 21 | 2,181 | 4,594 |
| description_facts → screening_fit | 40 | 6,587 | 9,719 |
| description_facts → screening_fit → preference_confirmation | 5 | 10,508 | 11,417 |

Forwarded 39 · downstream cost — · outcomes `{'excluded': 27, 'plausible': 18, 'strong': 21}`

Step digests `{'application_requirements': '7b4f245297ddd3ba739121be1be7348182c14e1b14610a626975ede4ef93e567', 'description_facts': '641494bc595435bc3a292bd984d0a4b9b8dcc3d8fc5c683a00b0f279fc5bb9af', 'preference_confirmation': '6a5280d1cbf74104c587f5142396918dce1be70ba5514b79ca5da42bb65d9694', 'qualification_confirmation': '770c62949466a3564a6463db3fca0cc3265aa5dacfd00e0c634b4d134a202799', 'requirement_confirmation': 'b930b62ebdbb32531ece1494bf7969fc921ba8350f372394e7f75c6cde9d1b73', 'research_facts': '32a717877235a6999be1db0e8585332a8a300afacce0a55e8eda16d206bb87f2', 'screening_fit': 'b2af72c3517396886ae066ce71bf77046c2e573b4b6956802afcb505a65f5370'}`

Cases missing expected citations 4 · unknowns preserved 0/0

| Case | Failed checks |
| --- | --- |
| `remote-unplaced-label-conflict` | evidence |
| `remote-broader-description-conflict` | evidence |
| `remote-unclear-hybrid-conflict` | evidence |
| `attendance-weekly-occasional-conflict` | outcome |
| `timezone-physical-range-conflict` | outcome |
| `timezone-physical-team-hours-conflict` | outcome |
| `pay-hard-cap-versus-mixed-currency-conflict` | outcome |
| `headquarters-toronto-conflict` | outcome |
| `headquarters-madrid-conflict` | outcome |
| `work-presales-deliverable-conflict` | outcome |
| `hybrid-advertised-remote-only-conflict` | evidence |
