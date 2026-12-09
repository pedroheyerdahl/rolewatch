# AI workflow rollout

This folder is temporary. It holds one prompt per block of work that brings `main` to the decisions in [AI workflows](../AI_WORKFLOWS.md). Block 9 deletes the folder.

Each prompt is self-contained and is handed to one agent as written. [review.md](review.md) is the code review the blocks answer, and [measurements.md](measurements.md) is the evidence collected before the rollout.

## How the numbering works

**A number is a batch.** A letter is one prompt and one pull request inside the batch. A prompt starts when everything in its **Starts after** row has merged.

```text
1 ─► 2 (a, b) ─► 3 (a to f) ─► 4 (a, c) ─► 5 (a, b) ─► 6 (a to c) ─► 7 ─► 8a, 8b, 8c ─────────────────────────────► 9
                                                                          8b ─► 8d, only if 8b keeps a Jev engine ─┘
```

Batches 1 to 7 have merged. 8a and 8b change screening decisions, so they start on a current decisions-set baseline: after block 7's location follow-ups and the screening label refresh merge, the baseline is rerun on `main`. 8c is judged by its own resolution check and starts now. 8d tunes the client of Jev, which only matters if 8b keeps its Jev engine. 9 removes what batch 8 leaves unused, so it waits for a recorded result from each of 8a to 8c, and from 8d unless 8b dropped it.

## Order

| Batch | Prompt | What it delivers | Class | Paid cap | Needs the owner |
|---|---|---|---|---|---|
| **1** | [1. Provider boundary](1-provider-boundary.md) | Step names, record and replay hook, named parameters, step digests | Neutral | \$0 | Merge |
| **2** | [2a. Evaluation runner](2a-eval-runner.md) | `python -m rolewatch.evals`, scorecards, CI replay | Neutral | \$1 | Evaluation keys |
| | [2b. Brief projections](2b-brief-projections.md) | One declaration of what each stage receives | Neutral | \$0 | Merge |
| **3** | [3a. Screening route](3a-screening-route.md) | The graph is the whole route, with Jev early exclusion as an opt-in. | Neutral on the default route | \$2 | Merge |
| | [3b. Screening sample](3b-screening-sample.md) | Fresh sample and challenge set | Data only | \$1 | Fresh database restore |
| | [3c. Title triage](3c-title-triage.md) | Target, baseline, batch cap | Behavior-changing | \$2 | Blind title labels and gate decision |
| | [3d. Discovery](3d-discovery.md) | Targets, baseline, budget sweep at the current defaults | Behavior-changing | \$6 | Merge |
| | [3e. Verification](3e-verification.md) | Page reader and preferred-employer targets | Failure path only | \$4 | Confirm about 40 lead labels |
| | [3f. Profile workflows](3f-profile-workflows.md) | Résumé, suggestion, and skill analysis targets | Data only | \$1 | Merge |
| **4** | [4a. Screening structure](4a-screening-structure.md) | Policy without model calls, shared confirmation, one rules table | Neutral on the default route | \$2 | Merge |
| | 4b. Preferred lead ranking | Retired. [idx-6](../job-index-rollout/idx-6-cutover.md) removes preferred-employer selection. | | \$0 | None |
| | [4c. Title escalation](4c-title-escalation.md) | Experiment: Jev decides titles, Luna takes the uncertain ones | Behavior-changing | \$2 | Gate decision |
| | 4d. Discovery lead scoring | Retired. [idx-6](../job-index-rollout/idx-6-cutover.md) removes the per-user planner. | | \$0 | None |
| **5** | [5a. Facts contract and policy](5a-facts-contract.md) | The typed `PostingFacts` record and the one `check` function, with no callers yet | Neutral | \$0 | Merge |
| | [5b. Cases and funnel data](5b-cases-and-funnel-data.md) | Incident set with forms and twins, private fact sample, funnel measurements | Data only | \$0 | Database restore, reported postings, 60 fact labels |
| **6** | [6a. Board facts](6a-board-facts.md) | Every adapter turns board fields into facts | Neutral | \$0 | Merge |
| | [6b. Application facts](6b-application-facts.md) | Structured form readers for five boards and one narrow classification step | Neutral | \$1 | Merge |
| | [6c. Description facts](6c-description-facts.md) | One user-independent extraction step with quotes checked in code, and the table that saves facts per posting version | Neutral | \$3 | Merge |
| **7** | [7. The funnel](7-funnel.md) | Screening becomes the funnel. The old route is deleted. | Behavior-changing | \$12 | Adjudicate, decide, deploy |
| **8** | [8a. Fit on facts](8a-fit-on-facts.md) | Experiment: the fit step reads facts in place of the description | Behavior-changing | \$3 | Gate decision |
| | [8b. Form stage engine](8b-fact-stage-engines.md) | Experiment: Jev for the closed questions in the application form stage. The description stage stays on Luna after the December 9 benchmark. | Behavior-changing | \$3 | Gate decision |
| | [8c. Exa Decisions](8c-exa-decisions.md) | Experiment: fill the headquarters fact | Behavior-changing | \$2 | Gate decision |
| | [8d. Jev transport](8d-jev-transport.md) | Experiment: `langchain-typesafe`. Runs after 8b, and only if 8b keeps a Jev engine. | Behavior-changing | \$2 | Gate decision |
| **9** | [9. Cleanup](9-cleanup.md) | Remnants removed, this folder deleted | Neutral | \$0 | Merge |

## Why the plan changed after batch 4

Batches 1 to 4 made every AI step measurable and restructured the screening route that existed. They did not change what that route asks the model for. The model still received the user's residence and returned eligibility verdicts, the simple checks ran after one large assessment call, and the application form was read last. Four location fixes in one day each patched one symptom and the next variant got through.

Batches 5 to 9 replace that route with the design in [the funnel](../AI_WORKFLOWS.md#33-the-funnel): one facts record per posting, fact stages from cheapest to most open-ended, and one function in code that applies the settings.

- **What carries over unchanged.** The evaluation runner, recording and replay, the scorecard and impact gate, step names and digests, and every target outside screening. The screening panel, the challenge set, the 24 reviewed postings, and the sealed sample keep their value, because they are postings with expected decisions and do not depend on how the route is built. The decisions set supersedes the 24 reviewed postings as the screening gate.
- **What is replaced.** The four screening node targets from 4a, the `screening_jev` recording, and the Jev early-exclusion route. Block 7 deletes them with the code they measure.
- **What was missing and is added.** References at the level of a fact, application forms in the fixtures, a check that the same input gives the same decision three times, and the share of unknowns by cause as a reported measure.
- **What the old batches 5 to 7 became.** The Jev or Luna route decision is now an engine choice for the application form stage, in 8b. The description stage stays on Luna, because Jev failed the December 9 location benchmark. Jev confirmations are gone with the confirmation chain. Time zones decided in code are part of `check` in 5a. Exa Decisions and the Jev transport are 8c and 8d. Cleanup is 9.

**No change to screening merges outside these blocks until block 7 has merged.** A production miss found meanwhile is added to the incident set in 5b's fixture and waits for block 7.

Batch 7 stands alone because it uses the sealed sample, which can be used once.

## Running alongside the job index rollout

The [job index rollout](../job-index-rollout/README.md) replaces per-user discovery with one shared job index. The two rollouts run independently, and the few links between them are listed in its README. The index uses the same facts record, so 6a maps every index source kind to board facts, 6c's table saves application and description facts once per posting version for every workspace and for the index, idx-4c runs 6c's extraction at index time where board facts leave a match fact unread, and idx-5 applies `check` to index candidates. [Running alongside the AI workflow rollout](../job-index-rollout/README.md#running-alongside-the-ai-workflow-rollout) lists those links. Nothing in this rollout waits for the index, and idx-5 does not wait for block 7. Per-user discovery stays in production until the index passes its [coverage gate](../job-index-rollout/README.md#coverage-gate). Three changes here follow from it:

- **4b and 4d are retired.** They tune preferred-employer selection and the per-user planner, which idx-6 deletes.
- **3d keeps the current search budget.** Its benchmarks merge, and `discovery_run` becomes the baseline that idx-6's cutover gate compares against. A budget change would be tuning code that has a removal date.
- **9 leaves discovery to idx-6.** Cleanup corrects the architecture docs for screening, title triage, and evaluation. idx-6 rewrites discovery.

## Merging a batch

1. **Each prompt is its own pull request against `main`.** The pull requests in a batch are siblings. None is based on another, so no stacked branches are needed.
2. **Merge a batch in letter order.** After each merge, the next pull request rebases onto `main` before it merges.
3. **A batch is finished when every pull request in it is merged or closed.** An experiment that the gate rejects keeps the default and records its result. It does not hold up the batch.
4. **The `screening-eval-iteration` branch does not merge.** It changes Luna prompts and policy without a scorecard, re-screens visible inbox jobs on a route switch, and its benchmark does not run the route it ships. Prompt 3a rebuilds its Jev route on `main`, and the branch's open pull request is closed when 3a merges.
5. **Hosted keeps the current route until block 7 merges.** Batches 5 and 6 add code that nothing in screening calls.

Rebases inside a batch are small, because prompts in a batch are scoped to different code. The places where two prompts in one batch touch the same file are:

| Batch | File | Who touches what |
|---|---|---|
| 3 | `server/rolewatch/graph.py` | 3a owns the screening functions. 3c touches only `triage_titles`. |
| 3 | `server/rolewatch/evals/targets/screening.py` | 3a owns the route. 3b adds the dataset builder. |
| 4 | `server/rolewatch/graph.py` | 4a owns the screening functions. 4c touches only `triage_titles`. |
| 5 | `server/tests/fixtures/posting_facts_eval.json` | 5b only. 5a's tests use hand-written facts and do not read it. |
| 6 | `server/rolewatch/boards/` | 6a adds `board_facts` and the adapter mappings. 6b owns `application.py`. |
| 6 | `server/rolewatch/ai_steps.py` and the digest file | 6b and 6c each add one step. Keep both entries and regenerate the digests. |
| 8 | `server/rolewatch/graph.py` | 8a touches the `fit` node only. 8c touches `research_facts` only. |
| 8 | `server/rolewatch/jev.py` | 8b calls `evaluate`. 8d, which starts after 8b, changes what is inside it. |
| All | Section 8 of `docs/AI_WORKFLOWS.md` | Every prompt deletes its own row. Two deletions of neighboring rows conflict. Keep both deletions. |

## What every prompt assumes

1. Read [AGENTS.md](../../AGENTS.md) and [AI workflows](../AI_WORKFLOWS.md) first. The prompt wins where it is more specific.
2. Prompts 1 to 4 give file and line references to `main` at `9c497e9`. Prompts 5 to 9 name functions only. Find the function by name. Run progress is stored in `run_steps` rows, and the worker claims work through leases in `worker.py` and `screening_runs.py`.
3. Deliver one pull request against `main` from a branch named for the prompt, such as `ai-1-provider-boundary`. Start the pull request title with the prompt's ID and a hyphen, such as `3a - Unify worker and benchmark screening routes`. A follow-up pull request for the same prompt uses the same prefix.
4. The pull request description has a section named **Impact evidence** with what the prompt asks for. A reviewer decides from that section using the [impact gate](../AI_WORKFLOWS.md#76-impact-gate): quality first, cost second, speed last. A change to screening also needs the gate's [decision set](../AI_WORKFLOWS.md#74-datasets-and-references) numbers.
5. In the same pull request, delete the prompt's row from section 8 of AI workflows, correct any sentence in [the architecture](../ARCHITECTURE.md) that the change makes false, and add the scorecard summary as `docs/ai-workflow-rollout/results/<id>.md`.
6. Paid runs use evaluation keys, always pass `--max-usd` at or below the cap in the table, and run on trusted code. Private data stays under `data/evals/`, which Git ignores. Nothing is uploaded to a third party.
7. Stop and report when a stop condition in the prompt is met. Do not widen the scope to work around it.
8. **A backfill runs dry first.** Any re-screen or backfill that can change what a user sees first runs without writing and reports how many jobs would move from hidden to shown and from shown to hidden, by reason, with examples of each. The owner approves that report before the backfill applies. The block 7 location backfill showed wrong-location jobs that a dry run would have caught.
9. **No automatic stop is silent.** A new budget cap, call limit, paused queue, or other automatic stop adds its event name to `stops.STOPS`, so the stop alerts email the owner. Until the stop alerts merge, the pull request lists each new stop under Owner actions.
10. When a prompt calls for recording and committing a panel, record locally with `--record` if evaluation keys are available. Run the command from `server/` with a relative `--dataset` because CI reads that path from the report header. Otherwise merge the pull request without the recording, run Model regression on `main` with `check=record` and the panel's target and dataset, and commit the downloaded artifact under `server/tests/fixtures/recordings/<name>/` in a follow-up pull request. That workflow has the OpenAI and AI Gateway evaluation keys and no Exa key, so a committed panel serves saved pages and search results and needs only model calls. To record on an engine that is not the default, pass `--set` locally or the workflow's `overrides` input, and commit the recording as `recordings/<target>_<engine>/`.
11. Do not add a flag to `server/rolewatch/evals/__main__.py` for one target. A target that builds a private dataset has its own entry point in its module, run as `python -m rolewatch.evals.targets.<target> --build DIR`.
12. `--set` accepts only constants listed in `ai_steps` under a step that the target's cases declare, and the value must have the constant's type. Give a new switch a default of its own type, such as `0` for no cap, and have every case declare the steps it runs.
13. Each prompt has a section named **Owner actions**. End the pull request description with a section of that name, and repeat it as the last thing in your final message when you finish. List every step the owner must take by hand, in order, under three headings: before merge, after merge, and at deploy. Start from the prompt's list, drop what you already did, and add what you found. Give exact inputs for each Model regression run, the directory each downloaded recording is committed to, every environment variable to set or remove on the API or the worker, every migration or backfill with its command, whether saved assessments re-version and what the re-screening costs, and the rollback. Write "None" under a heading with no step. A step you could not do yourself is never reported as done.

## Experiment procedure

Prompts 4c and 8a to 8d are experiments. Each tests one candidate against the baseline of the step it would change and ends adopted or dropped.

1. Implement the candidate as a second engine for its step, following [convention 9](../AI_WORKFLOWS.md#4-conventions-every-step-follows): one function with the step's input and output, selected by one engine constant in the step's module, listed in `ai_steps`, whose default keeps today's behavior. The candidate's own parameters are named constants too. Callers and other steps do not change.
2. Run the step's target twice on its development cases with a shared `--cache`: the baseline, then the candidate with `--set` on the switch and `--baseline` on the first report. Run that step's committed panel the same way.
3. Apply the [impact gate](../AI_WORKFLOWS.md#76-impact-gate) and the prompt's own adoption rule. Adopting a candidate changes a default, so the gain it must deliver and its p95 ceiling are recorded before the candidate run. The prompt's adoption rule is the proposed gain.
4. **Adopt:** flip the default and put the scorecard in the pull request. Keep the previous engine selectable with its tests. Commit a panel recording for each engine under its own directory, made with `--set` naming that engine, and record `recordings/<target>/` again on the new default. If the recordings cannot be made locally, delete `recordings/<target>/` in this pull request, because it no longer replays, and list the Model regression runs under Owner actions.
5. **Drop:** keep the default. The candidate still merges as a selectable engine when it runs correctly and its panel recording replays in CI, so it can be retried with `--set` when a model changes. The pull request carries the scorecard and the reason in `results/<id>.md`. The owner can ask for the code to be left out, and then only the result file merges.

## Decisions and prerequisites for the owner

| Item | Needed before | Detail |
|---|---|---|
| Record promotion thresholds before measurement | Before each default-change experiment | Use the confirmed thresholds in the [impact gate](../AI_WORKFLOWS.md#76-impact-gate) and the [4c adoption rule](4c-title-escalation.md#adopt-when). Agree the gain and p95 ceiling for other targets before opening their holdouts. |
| Evaluation keys with spending caps | Batch 2 | One each for OpenAI, Vercel AI Gateway, and Exa, separate from production keys. |
| Preserve private evaluation inputs | Before removing a worktree or restarting | Copy private datasets, confirmed labels, and reply caches to the primary checkout’s ignored `data/evals/` directory. Verify the copies before removing the originals. Keep the sealed `screening-sample` closed until block 7. |
| The three eligibility rules | Confirmed | Listed under Owner actions in [5a](5a-facts-contract.md#owner-actions): a question about authorization or a visa means the role hires in that country, named worksites with no remote option exclude a remote-only search, and a remote option with no stated hiring area takes the country of such a question or, without one, stays visible with the reason. |
| Report wrongly shown postings | Batch 5 | Give 5b the URL of every posting that reached an inbox wrongly. Each becomes an incident case with a twin. |
| Hold screening changes | Until block 7 merges | No screening policy change and no workspace cleanup. A new miss goes into the incident set. |
| Finish verification follow-up | On the next hosted search with a page-reader call and when rebuilding verification data | The developer owns the [open 3e checks](3e-verification.md#open-follow-up). Batch 4 and Batch 5 can proceed independently. |
| Restore a current hosted database locally | Batch 3 | Needed by 3b, 3d, and 3e. For 3c, supply pre-filter board snapshots and their saved briefs. The local database is a snapshot from December 1. [Backups and recovery](../OPERATIONS.md#backups-and-recovery) |
| Decide on the Luna-side changes on `screening-eval-iteration` | After batch 3 | Prompt 3a leaves them on the branch at `1a32c73`: a location confirmation for researched restrictions, a reordered location policy, prompt edits, and a mixed-currency pay guard. The remote-location rule on `main` lives in the same functions. The challenge baseline from 3b shows which of the failures they targeted still occur on `main`. Each one still needed returns as its own pull request with a paired scorecard. |
| Target seniority as a hard filter | Outside this rollout | Today it ranks. Changing it is a product decision. |
| 6c run agreement | Decided 2026-12-08 | Agreement below 95% on four fact groups is accepted for now, because the runs that differ state the same fact or none. Block 7 owns tightening it when description facts start deciding visibility. [6c results](results/6c.md) |
| 5b answer key | Decided 2026-12-08 | The owner confirmed 5b's expected decisions. Block 7 scores against them as committed. |
