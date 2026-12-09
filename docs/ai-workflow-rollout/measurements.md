# Measurements to date

These are the results the decisions in [AI workflows](../AI_WORKFLOWS.md) rely on, taken from the development sessions before the runner existed. Scorecards from the rollout go in `results/`, one file per block. Samples are small, most used one person's Search Brief, and several were tuned and scored on overlapping cases. They justify directions and identify failure modes. They do not certify equivalence between engines.

## Title triage

| Sample | Luna or the model live at the time | Jev |
|---|---|---|
| 96 titles in 12-title batches, first pilot | 6.27 s median per batch, \$0.0123 | 0.68 s, \$0.0005 |
| 64 labeled titles from eight boards | 2 worth-reading titles dropped, 4 off-target passed | 0 dropped and 7 passed, then 1 and 4 once descriptions settled disagreements |
| 160 labeled titles | 10 worth-reading titles dropped, 8 off-target passed | 4 dropped, 29 passed |
| Four full boards, 1,432 titles | \$0.0079, 19.2 s median per board | \$0.0172, 10.5 s, 364 more titles forwarded |

Three findings shaped the requirements. An exclusion-framed question let a customer success title through at an off-target score of 0.64 to 0.67 until customer success was added to the avoid list, which raised it to 0.92, and a question framed around the target work caught it with no avoid entry. Giving the role's primary function more weight than team or product names cut off-target passes from 9 to 3 across 120 titles. Of the ten titles Luna dropped in the 160-title set, one had been skipped by the user after reading, six had only automated exclusions, and three had no decision, so the label measured whether a title deserved a read and nothing about whether the job was wanted.

Operational details matter at this stage. The live model returned a title position outside the batch on a 295-title board until titles carried explicit IDs. Luna failed to parse one labeled batch twice, and a parse failure passes every title through. Jev's score for the same title moved by a few points between identical runs.

## Location and eligibility

| Sample | Result |
|---|---|
| 80 saved postings, yes-or-no question at a 0.70 cutoff | Jev matched 12 of 22 exclusions. A 0.50 cutoff matched 17. A three-way choice (allows, requires elsewhere, unclear) matched 21 at 0.70, and reversing option order changed nothing. |
| 72 saved postings | Jev matched 21 of 24 exclusions and would also have dropped 16 openings marked unclear. Requiring an exact quote cut those to 2 and reduced matches to 15. |
| 36 labeled postings | Unsupported drops: live 4, Jev 0. Missed restrictions: live 2, Jev 4, then 0 after the question selected the quote and the eligibility answer in one request. |
| 38 postings from two production searches | Valid restrictions caught: Jev 9 of 9, live 8 of 9. Unsupported drops: Jev 0, live 10, most of them citing a country and a remote label from listing metadata. |

The recurring failure was a correct quote supporting a false conclusion. A careers-page label of United States and Remote, quarterly travel, an allowed time-zone range, and an office address were each read as a residence requirement at least once. An explicit "remote across EMEA" was missed at a conflict score of 0.62. A comparison that omitted the saved work arrangements counted correct decisions as disagreements.

## Whole-posting screening

| Sample | Result |
|---|---|
| 558 saved decisions and applications, 420 with usable descriptions, 116 blind-reviewed | 19 confirmed conflicts had been shown: 7 off-target primary work, 7 mandatory missing skill, 3 work arrangement, 2 pay below minimum. Missing skills now flag an opening for review. |
| 86 archived location exclusions | 45 stayed excluded under the evidence rule. 41 returned to review for insufficient evidence. |
| 36 saved postings labeled by applied or skipped, first shared policy | False drops went from 1 to 2 of 12 and missed exclusions from 11 to 14 of 24. The change was held and revised. |
| 24 labeled production postings, research disabled | Jev alone: 0 false drops, 2 missed conflicts, 1.4 s median, \$0.0139. Luna alone: 1 and 1, 16.0 s, \$0.0446. The previous live model cost about \$0.31. |
| The same 24 with live Exa research | Luna alone and Jev then Luna agreed on all 24, with 1 false keep and 1 false drop each. Cost \$0.107 against \$0.086. Median 15.9 s against 2.8 s. For openings both kept, 21.8 s against 23.6 s. |

Jev alone could not qualify an opening for Recommended, ask a profile question, or research eligibility, which is why the composed route exists. A second Jev call that checks the cited passage before a location exclusion removed a repeatable false drop caused by quarterly travel.

## Discovery

Five full searches at an eight-query cap each used all eight queries and found 27 new verified openings in total, with 128 leads left unverified in the latest run. Extending one recorded search from 8 to 23 queries in an isolated replay found 23 more verified openings. Eleven would have reached Review, seven were eligible from Brazil, and four of those were rated strong or plausible, at about \$1.11 in added search and screening cost, or \$0.16 per additional eligible opening. The cap now allows 24 searches and 72 inspections.

## Capacity and budgets

Benchmarks and production both stalled on budgets several times. A daily screening cap deferred title triage on 94 of 110 watched boards and left 9,473 assessments queued, so no shadow samples were captured. An exhausted OpenAI balance produced an evaluation run that scored 2 of 35 cases, and a \$1 key cap stopped Jev mid-comparison. An engine switch that blocked OpenAI across the app paused adaptive discovery, Jobgether, and preferred-employer search, and its projected savings came partly from finding fewer jobs.
