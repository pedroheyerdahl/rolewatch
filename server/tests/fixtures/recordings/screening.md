## Evaluation for screening

Revision `dbc0806161a107e095f18c1badce81c9aaa57e11` · record · screening · `tests/fixtures/screening_eval.json` (screening-v4)

Splits development · pricing 2026-12-06 · budget `{'max_usd': 3.0, 'max_calls': 400}`
Models `{'application_requirements': ['openai:gpt-6-luna'], 'description_facts': ['openai:gpt-6-luna'], 'preference_confirmation': ['openai:gpt-6-luna'], 'qualification_confirmation': ['openai:gpt-6-luna'], 'requirement_confirmation': ['openai:gpt-6-luna'], 'research_facts': ['openai:gpt-6-luna'], 'screening_fit': ['openai:gpt-6-luna']}` · overrides `{}`
Impact thresholds `{'primary_gain_per_100': 1, 'cost_gain_fraction': 0.1, 'p95_gain_fraction': 0.1, 'overall_p95_ratio': 1.1, 'retained_p95_ratio': 1.1}`

Attempted 35/35 · completed 35 · comparable 35

Coverage statuses `{'ok': 35}`

Primary errors 0/35 · secondary errors 3/35
Independent groups 1

Production cost $0.013758 · $0.000393 per item · $0.393091 per 1,000 items
Evaluation spend $0.013758 from 60 live calls · unreported live cost up to $0.000000

| Provider or step | Calls | Cost | Cost basis | p50 ms | p95 ms |
| --- | ---: | ---: | --- | ---: | ---: |
| openai | 60 | $0.013758 | usage estimate | — | — |
| `description_facts` | 33 | $0.007075 |  | 3,120 | 4,706 |
| `preference_confirmation` | 2 | $0.000080 |  | 1,084 | 1,200 |
| `screening_fit` | 25 | $0.006603 |  | 3,472 | 7,782 |

| Item path | Items | p50 ms | p95 ms |
| --- | ---: | ---: | ---: |
| all completed items | 35 | 5,982 | 10,833 |
| description_facts | 8 | 3,281 | 4,181 |
| description_facts → screening_fit | 23 | 7,186 | 9,351 |
| description_facts → screening_fit → preference_confirmation | 2 | 11,907 | 12,982 |
| no provider call | 2 | 0 | 0 |

Forwarded 22 · downstream cost — · outcomes `{'excluded': 13, 'strong': 15, 'plausible': 5, 'needs_review': 2}`

Step digests `{'application_requirements': '7b4f245297ddd3ba739121be1be7348182c14e1b14610a626975ede4ef93e567', 'description_facts': '641494bc595435bc3a292bd984d0a4b9b8dcc3d8fc5c683a00b0f279fc5bb9af', 'preference_confirmation': '6a5280d1cbf74104c587f5142396918dce1be70ba5514b79ca5da42bb65d9694', 'qualification_confirmation': '770c62949466a3564a6463db3fca0cc3265aa5dacfd00e0c634b4d134a202799', 'requirement_confirmation': 'b930b62ebdbb32531ece1494bf7969fc921ba8350f372394e7f75c6cde9d1b73', 'research_facts': '32a717877235a6999be1db0e8585332a8a300afacce0a55e8eda16d206bb87f2', 'screening_fit': 'b2af72c3517396886ae066ce71bf77046c2e573b4b6956802afcb505a65f5370'}`

Cases missing expected citations 1 · unknowns preserved 7/7

| Case | Failed checks |
| --- | --- |
| `unrestricted-all-blocked` | outcome, location_scope |
| `tiered-usd-pay` | evidence |
| `citizenship-declared-conflict` | outcome, screening_criterion |
| `predictive-modeling-is-primary` | outcome, primary_work, screening_criterion |
| `agent-infrastructure-is-primary` | primary_work |
