# AI workflow rollout

This folder is temporary. It holds one prompt per block of work that brings `main` to the decisions in [AI workflows](../AI_WORKFLOWS.md). Block 7 deletes the folder.

Each prompt is self-contained and is handed to one agent as written. [review.md](review.md) is the code review the blocks answer, and [measurements.md](measurements.md) is the evidence collected before the rollout.

## How the numbering works

**A number is a batch.** Every prompt with the same number is handed out at the same time, from the same `main`, and the whole batch merges before the next number is prompted. A letter is one prompt and one pull request inside the batch.

```text
1 ─► 2 (a, b) ─► 3 (a to f) ─► 4 (a, c) ─► 5 ─► 6 (a to d) ─► 7
```

No prompt depends on another prompt in its own batch. Every prompt depends only on earlier batches.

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
| | 4b. Preferred lead ranking | Retired. [idx-5](../job-index-rollout/idx-5-cutover.md) removes preferred-employer selection. | | \$0 | None |
| | [4c. Title escalation](4c-title-escalation.md) | Experiment: Jev decides titles, Luna takes the uncertain ones | Behavior-changing | \$2 | Gate decision |
| | 4d. Discovery lead scoring | Retired. [idx-5](../job-index-rollout/idx-5-cutover.md) removes the per-user planner. | | \$0 | None |
| **5** | [5. Screening default](5-screening-default.md) | Decides whether Jev early exclusion becomes the default | Behavior-changing | \$8 | Adjudicate, decide |
| **6** | [6a. Jev confirmations](6a-jev-confirmations.md) | Experiment | Behavior-changing | \$2 | Gate decision |
| | [6b. Time zone in code](6b-time-zone-in-code.md) | Experiment | Behavior-changing | \$2 | Gate decision |
| | [6c. Exa Decisions](6c-exa-decisions.md) | Experiment | Behavior-changing | \$2 | Gate decision |
| | [6d. Jev transport](6d-jev-transport.md) | Experiment: `langchain-typesafe` | Behavior-changing | \$2 | Gate decision |
| **7** | [7. Cleanup](7-cleanup.md) | Remnants removed, this folder deleted | Neutral | \$0 | Merge |

Batch 5 stands alone because it measures the screening route on a sample that can be used once. No other change to screening may land while it runs. The screening experiments wait in batch 6 for that reason.

## Running alongside the job index rollout

The [job index rollout](../job-index-rollout/README.md) replaces per-user discovery with one shared job index. The two rollouts run as interleaved waves after batch 3, one batch of each at a time, on code that does not overlap. The [wave table](../job-index-rollout/README.md#running-alongside-the-ai-workflow-rollout) is the schedule. Three changes here follow from it:

- **4b and 4d are retired.** They tune preferred-employer selection and the per-user planner, which idx-5 deletes.
- **3d keeps the current search budget.** Its benchmarks merge, and `discovery_run` becomes the baseline that idx-5's cutover gate compares against. A budget change would be tuning code that has a removal date.
- **7 leaves discovery to idx-5.** Cleanup corrects the architecture docs for screening, title triage, and evaluation. idx-5 rewrites discovery.

## Merging a batch

1. **Each prompt is its own pull request against `main`.** The pull requests in a batch are siblings. None is based on another, so no stacked branches are needed.
2. **Merge a batch in letter order.** After each merge, the next pull request rebases onto `main` before it merges.
3. **A batch is finished when every pull request in it is merged or closed.** An experiment that the gate rejects keeps the default and records its result. It does not hold up the batch.
4. **Start the next number only after the batch is finished.**
5. **The `screening-eval-iteration` branch does not merge.** It changes Luna prompts and policy without a scorecard, re-screens visible inbox jobs on a route switch, and its benchmark does not run the route it ships. Prompt 3a rebuilds its Jev route on `main`, and the branch's open pull request is closed when 3a merges.
6. **Hosted stays on the Luna route until batch 5 decides.** Prompts 3a and 4a ship the Jev route as an opt-in setting only.

Rebases inside a batch are small, because prompts in a batch are scoped to different code. The places where two prompts in one batch touch the same file are:

| Batch | File | Who touches what |
|---|---|---|
| 3 | `server/rolewatch/graph.py` | 3a owns the screening functions. 3c touches only `triage_titles`. |
| 3 | `server/rolewatch/evals/targets/screening.py` | 3a owns the route. 3b adds the dataset builder. |
| 4 | `server/rolewatch/graph.py` | 4a owns the screening functions. 4c touches only `triage_titles`. |
| 6 | `server/rolewatch/graph.py` and the screening panel recordings | 6a owns the `confirm` node, 6b the eligibility schema and policy. Each one that is adopted reruns its paired scorecard after rebasing and re-records the panel. The shared cache makes the rerun cheap. |
| All | Section 8 of `docs/AI_WORKFLOWS.md` | Every prompt deletes its own row. Two deletions of neighboring rows conflict. Keep both deletions. |

## What every prompt assumes

1. Read [AGENTS.md](../../AGENTS.md) and [AI workflows](../AI_WORKFLOWS.md) first. The prompt wins where it is more specific.
2. File and line references are to `main` at `9c497e9`. Find the function by name when lines have moved. Run progress is stored in `run_steps` rows, and the worker claims work through leases in `worker.py` and `screening_runs.py`.
3. Deliver one pull request against `main` from a branch named for the prompt, such as `ai-1-provider-boundary`. Start the pull request title with the prompt's ID and a hyphen, such as `3a - Unify worker and benchmark screening routes`. A follow-up pull request for the same prompt uses the same prefix.
4. The pull request description has a section named **Impact evidence** with what the prompt asks for. A reviewer decides from that section using the [impact gate](../AI_WORKFLOWS.md#76-impact-gate): quality first, cost second, speed last.
5. In the same pull request, delete the prompt's row from section 8 of AI workflows, correct any sentence in [the architecture](../ARCHITECTURE.md) that the change makes false, and add the scorecard summary as `docs/ai-workflow-rollout/results/<id>.md`.
6. Paid runs use evaluation keys, always pass `--max-usd` at or below the cap in the table, and run on trusted code. Private data stays under `data/evals/`, which Git ignores. Nothing is uploaded to a third party.
7. Stop and report when a stop condition in the prompt is met. Do not widen the scope to work around it.
8. When a prompt calls for recording and committing a panel, record locally with `--record` if evaluation keys are available. Run the command from `server/` with a relative `--dataset` because CI reads that path from the report header. Otherwise merge the pull request without the recording, run Model regression on `main` with `check=record` and the panel's target and dataset, and commit the downloaded artifact under `server/tests/fixtures/recordings/<name>/` in a follow-up pull request. That workflow has the OpenAI and AI Gateway evaluation keys and no Exa key, so a committed panel serves saved pages and search results and needs only model calls. To record on an engine that is not the default, pass `--set` locally or the workflow's `overrides` input, and commit the recording as `recordings/<target>_<engine>/`.
9. Do not add a flag to `server/rolewatch/evals/__main__.py` for one target. A target that builds a private dataset has its own entry point in its module, run as `python -m rolewatch.evals.targets.<target> --build DIR`.
10. `--set` accepts only constants listed in `ai_steps` under a step that the target's cases declare, and the value must have the constant's type. Give a new switch a default of its own type, such as `0` for no cap, and have every case declare the steps it runs.
11. Each prompt has a section named **Owner actions**. End the pull request description with a section of that name, and repeat it as the last thing in your final message when you finish. List every step the owner must take by hand, in order, under three headings: before merge, after merge, and at deploy. Start from the prompt's list, drop what you already did, and add what you found. Give exact inputs for each Model regression run, the directory each downloaded recording is committed to, every environment variable to set or remove on the API or the worker, every migration or backfill with its command, whether saved assessments re-version and what the re-screening costs, and the rollback. Write "None" under a heading with no step. A step you could not do yourself is never reported as done.

## Experiment procedure

Prompts 4c and 6a to 6d are experiments. Each tests one candidate against the baseline of the step it would change and ends adopted or dropped.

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
| Preserve private evaluation inputs | Before removing a worktree or restarting | Copy private datasets, confirmed labels, and reply caches to the primary checkout’s ignored `data/evals/` directory. Verify the copies before removing the originals. Keep the Batch 5 holdout closed until the screening candidate is frozen. |
| Freeze the screening baseline | Before Batch 5 | Keep the merged revisions and measured results together. Land any further screening change with a paired scorecard before freezing the baseline, or schedule it after Batch 5. See the [Batch 3 follow-up](results/batch-3-follow-up.md). |
| Finish verification follow-up | On the next hosted search with a page-reader call and when rebuilding verification data | The developer owns the [open 3e checks](3e-verification.md#open-follow-up). Batch 4 and Batch 5 can proceed independently. |
| Restore a current hosted database locally | Batch 3 | Needed by 3b, 3d, and 3e. For 3c, supply pre-filter board snapshots and their saved briefs. The local database is a snapshot from December 1. [Backups and recovery](../OPERATIONS.md#backups-and-recovery) |
| Decide on the Luna-side changes on `screening-eval-iteration` | After batch 3 | Prompt 3a leaves them on the branch at `1a32c73`: a location confirmation for researched restrictions, a reordered location policy, prompt edits, and a mixed-currency pay guard. The remote-location rule on `main` lives in the same functions. The challenge baseline from 3b shows which of the failures they targeted still occur on `main`. Each one still needed returns as its own pull request with a paired scorecard. |
| Target seniority as a hard filter | Outside this rollout | Today it ranks. Changing it is a product decision. |
