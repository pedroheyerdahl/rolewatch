# idx-6 cutover

The pull request makes the index the only way runs find openings and removes
per-user discovery. The build-step-1 gates did not hold on 2026-12-09, so it is
held: it must not merge until they pass. Until then main keeps per-user
discovery, the matching shadow, and the coverage checks running to collect the
evidence.

## Gates on 2026-12-09

Figures from production read-only SQL, 2026-12-09 around 21:00 UTC.

| Gate | Bar | Figure | State |
|---|---|---|---|
| idx-4f deployed | Migration 35 live | Production at migration 35 (checked by the owner, 21:24 UTC) | Holds |
| Coverage | 95% of user finds since the index's first crawl, each scored at its latest find, per source kind with 50 or more (owner, 2026-12-09; no weekly streak) | Rescore after the Workday import (2026-12-11 00:25 UTC): 558 of 584 (95.5%); without Workday 98.9%; Greenhouse, Ashby, Lever and SmartRecruiters 100%; Workday 23 of 43 (18 held only after the find) and web pages 16 of 22, both under 50 finds. Earlier: 74% on the 2026-12-09 forensics, 29.4% under the original 30-day scoring | Holds |
| Matching: recall at the cut | 90% on 200 strong positives from 5 workspaces | Recall check on prod facts (2026-12-11, 193 strong positives from 5 workspaces, exact ranking over the 2.1M-opening index, unread location reads assumed settled, board facts parsed in code with this branch's parsers including Workday URL places): **176 (91%) at the 2,000 cut** with the 0.14 confirmed lift; 166 (86%) at 1,000, 183 (95%) at 3,000. Before Workday URL places: 159 at 1,000, 166 at 2,000. Openings below the evaluated depth could add an estimated 15 to 80 confirmed intruders in three accounts, and none of those accounts has a positive ranked 1,500 to 2,000. The 3 reader-error drops count as misses. First shadow (2026-12-09): 31 of 89 (35%) at 1,000 | Passes offline; confirm on the first live runs |
| Matching: no wrong drops | Every dropped positive explained by a stated fact | Shadow: 0 of 89 strong positives dropped by the check (2 of 319 dismissed excluded) | Holds |
| Matching speed | Not a gate: the owner accepted about 15 s per search (2026-12-11) | Shadow: p50 12.3 s, p95 15.4 s over 23 runs | Not gating |
| End-to-end recall, inbox yield, title triage | Measured during the reversible live rollout | Not measured | Open |
| Screening defaults on index traffic | Composed `screening` scorecard on a fresh sample of index candidates | Not run: needs index candidates and the work Mac's evaluation keys | Open |
| Total spend | Index plus workspace spend at most today's discovery spend, or the owner accepts | See below | Owner's call |

## Spend

Per-user discovery over the last 14 days: 56 full searches, \$26.55 of Exa
(2,973 calls) across workspaces, about \$0.47 a search and \$1.90 a day, plus
its share of \$61.35 of workspace OpenAI spend that also covers screening.

The index workspace recorded \$8.02 on 2026-12-09: \$5.03 OpenAI (description
facts, with the facts cap temporarily at \$60), \$1.60 embeddings, and \$1.39
Exa for source discovery. At today's search volume the index costs more per
day than per-user discovery did, and the gap narrows as searches grow, because
the index is paid once for every workspace. Screening cost per index candidate
is not measured yet.

## Jobgether and Hacker News

Over 30 days, Hacker News Jobs added 44 verified openings and Jobgether 7, out
of more than 4,000. Every board they pointed to was already in the registry, so
neither gets its own reader. Jobgether ads stay leads, and its own Lever board
stays rejected.

## Posting state hand-over

Per-user discovery kept jobs open by reading boards nobody watches and web
pages again. A read-only approximation on production:

| Jobs | Count |
|---|---:|
| Awaiting a decision, open only through those sightings | about 2,691 |
| Of those, held open in the index by posting key | about 2,030 |
| Of those, not in the index | about 669 (Workday 522, which idx-4g should cover) |
| Applications with such sightings | about 131 |
| Applications no source sights, with an exact open index match | 40 (owner's count) |

`python -m rolewatch.pilot hand-over-postings` reports the exact figures per
workspace and changes nothing; `--apply` makes the change. No migration is
added: `discovery_leads`, `index_matches`, `run_steps.search_count`, and
`screening_usage.preferred_attempts` are dropped by the next idx-6 pull request
once the owner no longer needs the rollback.
