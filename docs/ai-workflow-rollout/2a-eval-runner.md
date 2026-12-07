# 2a. Evaluation runner

| | |
|---|---|
| Pull request title | Starts with `2a - ` |
| Batch | 2, prompted with 2b |
| Starts after | Batch 1 is merged |
| Class | Neutral. Tooling only. |
| Paid runs | One recording of the synthetic panel, capped at \$1 |

## Goal

One command benchmarks any AI step and reports quality, cost, and latency: `python -m rolewatch.evals <target>`. It replaces `matcher_replay` and adds what that tool lacks: per-step cost, parameter overrides, recording, and replay.

## Read first

- `server/rolewatch/matcher_replay.py` in full. Its pairing on input digests, evidence-group validation, verdicts, and reports are the core to keep.
- `server/tests/unit/test_matcher_replay.py` and `server/tests/fixtures/screening_eval.json`.
- `.github/workflows/model-regression.yml` and the sections "Replay saved assessments" and "Screening evaluation panel" in `docs/DEVELOPMENT.md`.
- [Benchmark process](../AI_WORKFLOWS.md#7-benchmark-process), which is the specification.

## Build

1. **Package.** `server/rolewatch/evals/` with the command in `__main__.py` and one module per target under `targets/`. Load a target with `importlib.import_module(f"rolewatch.evals.targets.{name}")`. There is no registry to edit.
2. **Target interface.** A target module exposes four functions and nothing else is required of it:
   - `cases(args)` yields cases with `id`, `group`, `input`, `expected`, and `split`.
   - `run(case)` calls the production function and returns its output.
   - `score(case, output)` returns one row.
   - `summary(rows)` returns the quality block, including the primary and secondary error counts.
3. **Flags.** `--dataset PATH`, `--workspace UUID`, `--current-brief`, `--baseline report.json`, `--set module.CONSTANT=value` (repeatable), `--record DIR`, `--replay DIR`, `--cache DIR`, `--max-usd`, `--max-calls`, `--repeat N`, `--out PATH`, `--markdown PATH`.
   - `--set` accepts only constants listed in `ai_steps` for the steps the target runs, applies them with `setattr` on the listed module before the run, and records them in the header. The listed module is the one that reads the constant, so the override reaches the code.
   - `--record` saves each reply under its step and request digest. `--replay` answers only from saved replies and marks a case `needs_recording` on a miss. `--cache` answers from a saved reply on a hit and calls and saves on a miss. All three use the observer from block 1. The request is never written to disk.
   - For `--replay`, install the observer through `replay_provider_calls(observer, providers=...)` with the providers enabled in the recorded run. This enables the workflow's provider gates without credentials and rejects live dispatch even if credentials are present.
   - `--max-usd` is a hard cap. Before a live call is dispatched, the observer takes a lock and adds the call's worst-case cost to a held total. When spent plus held plus that cost would exceed the cap, it refuses the call and the case is marked `budget_exhausted`. After the call, it releases the hold and adds the actual cost to spent. A reply served from a recording spends nothing against the cap and reserves nothing.
4. **Scorecard.** JSON and Markdown with the blocks in [the scorecard](../AI_WORKFLOWS.md#75-scorecard). Cost and latency are what production would incur, per step and per item: every call counts at the cost and latency saved with its reply, whether the call was live or served from a recording. Otherwise the arm that runs second on a shared cache would look cheaper only because it ran second. What the run actually spent, live calls only, is reported as a separate figure. With `--baseline`, list every changed case and print the gate verdict: `neutral`, `pass`, `needs_owner`, `reject`, or `inconclusive`, computed from the thresholds in [the impact gate](../AI_WORKFLOWS.md#76-impact-gate). Record the predeclared gain and p95 ceilings in the header. A component replay can report its own result. A screening promotion verdict requires the traffic cost, live p95 and adjudicated feature evidence from block 5. Missing inputs yield `inconclusive`. Cover equal quality with 9% higher cost and worse p95, a newly lost warranted question, and a qualifying cost saving within both latency ceilings.
5. **Port screening.** Target `screening` runs the graph the worker invokes, in history mode and fixture mode, with labels from applied and skipped decisions as today. Target `screening_jev` keeps what `--engine jev` does today. Move the tests to `server/tests/unit/test_evals.py` with unchanged expectations, then delete `matcher_replay.py` and its test file.
6. **Workflow and docs.** `model-regression.yml` takes a `target` input, default `screening`, and keeps `engine` by mapping `jev` to `screening_jev`. Rewrite the two `docs/DEVELOPMENT.md` sections for the new command.
7. **Recording in CI.** From `main` after this code works, record the panel once:

   ```sh
   uv run --locked --python 3.12 --directory server python -m rolewatch.evals screening \
     --dataset tests/fixtures/screening_eval.json \
     --record tests/fixtures/recordings/screening --max-usd 1 \
     --out tests/fixtures/recordings/screening/report.json
   ```

   Commit the recordings. They hold synthetic data only. Add a step to the server job in `.github/workflows/ci.yml` that loops over every directory under `tests/fixtures/recordings/`, reads the target and dataset from that directory's `report.json`, runs the target with `--replay` and `--baseline` against that report, and fails on any changed case or `needs_recording`. The replay applies the `--set` overrides saved in that report's header, so a directory can hold a recording for an engine that is not the default. A later block adds a panel or an engine by committing a recording directory, with no edit to the workflow.

## Leave alone

- Production modules, apart from imports that moved.
- The comparison commands inside `jev.py`.
- LangSmith. The runner uses its own loop with a thread pool. [Tooling](../AI_WORKFLOWS.md#6-tooling)
- New targets beyond the two ported ones.

## Done when

- The ported tests pass unchanged.
- The CI replay step passes with no keys set.
- A `--set` naming an unknown constant fails with the list of valid ones.
- A second run with `--cache` on the same directory makes no provider calls and reports the same results and the same cost, with zero spent.
- A unit test runs stubbed calls of known cost through the thread pool and shows that spent plus held never exceeds the cap.

## Impact evidence

The paid recording run's scorecard, and a comparison of its per-case outcomes with the latest Model regression artifact for `main`. List any case that differs and state whether a repeat reproduces it.

## Owner actions

**Before merge**

- Give the agent an OpenAI evaluation key for the one recording run.

**After merge**

- None when the agent recorded the panel locally. Otherwise: Run Model regression on `main` with `check=record`, `target=screening`, and commit the downloaded recording as `server/tests/fixtures/recordings/screening/` in a follow-up pull request.

**At deploy**

- None. Tooling only.

## Stop and report if

- No evaluation key is available for the recording run. Deliver everything else and say the recording is missing.
- The recorded replies for the panel exceed 2 MB in total.
