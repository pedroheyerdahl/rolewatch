# 4c. Jev title triage with escalation to Luna

| | |
|---|---|
| Pull request title | Starts with `4c - ` |
| Batch | 4, prompted with 4a |
| Starts after | Batch 3 is merged |
| Class | Behavior-changing experiment. It merges only if the gate adopts it. |
| Paid runs | Paired runs, capped at \$2 |
| Needs the owner | The gate decision |

## Goal

Test whether Jev can decide titles, with only the uncertain ones sent to Luna, and drop fewer titles worth reading than Luna alone without raising all-in cost.

## Read first

- `triage_titles` in `server/rolewatch/graph.py`, `board_title_filter` in `server/rolewatch/worker.py`, and the `title_triage` target from block 3c.
- `title_choices` and `excluded_titles` in `server/rolewatch/jev.py`.
- The title tables in [measurements.md](measurements.md). On four full boards, Jev alone cost 2.2 times as much as Luna and forwarded 364 more titles.
- The saved 3c title-triage dataset in the primary checkout’s ignored `data/evals/title-triage/`. Use it for the development sweep and save new private artifacts in the primary checkout before removing the worktree.
- [Experiment procedure](README.md#experiment-procedure) and the [impact gate](../AI_WORKFLOWS.md#76-impact-gate).

## Build

1. Add `TITLE_TRIAGE_ENGINE = "luna"` and `TITLE_ESCALATION_BAND = (0.30, 0.80)` in `graph.py`, where `triage_titles` reads them, and list both in `ai_steps`. The batch size stays `worker.TITLE_TRIAGE_BATCH` from block 3c.
2. When the engine is `jev`, Jev scores each title. A conflict probability above the band excludes the title, below the band keeps it, and inside the band sends it to the existing Luna call.
3. A Jev failure sends the whole batch to Luna.

## Measure

Record the confirmed title-drop gain and p95 ceiling in the scorecard before the candidate run. Use the existing OpenAI and AI Gateway evaluation credentials. If either is unavailable, report which one is missing before attempting the paired run.

On `data/evals/title-triage/` with a shared `--cache`, pair the Luna baseline against the candidate. Sweep the band over `(0.30, 0.80)`, `(0.20, 0.90)`, and `(0.50, 0.80)`, and `worker.TITLE_TRIAGE_BATCH` over 25, 50, and 100 in the Jev arm. Jev evaluates each question against the request's whole state, so report cost per title at each batch size. Report protected titles dropped, wasted titles forwarded, the share escalated, and all-in cost including downstream.

## Adopt when

Apply the impact gate to the selected band on fresh pre-filter board inputs using the blind title labels and drop audit from 3c. Require fewer protected titles dropped, all-in cost no higher than 110% of Luna, and p95 no higher than 110% of Luna at matching concurrency.

## Leave alone

- `TITLE_TRIAGE_PROMPT`.
- The cache key, apart from adding the engine and band so decisions from one engine are not reused by the other.

## Owner actions

**Before merge**

- Decide from the scorecard: adopt, or keep the default.

**After merge**

- None when the agent recorded the panels locally. For each recording that is missing, run Model regression on `main` with `check=record`, `target=title_triage`, and commit the downloaded artifact in a follow-up pull request:
  - `overrides=graph.TITLE_TRIAGE_ENGINE=jev`, committed as `server/tests/fixtures/recordings/title_triage_jev/`.
  - `overrides=graph.TITLE_TRIAGE_ENGINE=luna`, committed as `server/tests/fixtures/recordings/title_triage_luna/`.
  - After an adoption, no `overrides`, committed as `server/tests/fixtures/recordings/title_triage/`.

**At deploy**

- None while the default is unchanged. If adopted, set `AI_GATEWAY_API_KEY` on the worker and `ROLEWATCH_JEV_DAILY_CALL_LIMIT` on the API and the worker before the deploy. The rollback is reverting the default of `TITLE_TRIAGE_ENGINE`.
- The title cache key includes the engine and the band, so each board decides its titles again once after a switch. State the estimated cost.

## Stop and report if

- Every arm forwards more wasted titles than the gate allows. Report the best arm and drop the experiment.
- The step's baseline scorecard is older than the last change to that step. Rerun the baseline first.
