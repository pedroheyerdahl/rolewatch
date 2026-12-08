# 8d. langchain-typesafe as the Jev client

| | |
|---|---|
| Pull request title | Starts with `8d - ` |
| Batch | 8 |
| Starts after | 8b is merged, and only if 8b kept a Jev engine for at least one stage. If it kept none, this prompt is dropped and 9 removes `jev.py` once nothing else uses it. |
| Class | Behavior-changing experiment. It merges only if the gate adopts it. |
| Paid runs | Paired runs, capped at \$2 |
| Needs the owner | The gate decision |

## Goal

Test whether `TypeSafeClassifier` from `langchain-typesafe` can replace the hand-written request and response parsing in `jev.py` while Rolewatch keeps its accounting.

## Read first

- `evaluate`, `read_probability`, and `read_choice` in `server/rolewatch/jev.py`.
- [The LangChain integration](https://docs.langchain.com/oss/python/integrations/providers/typesafe).
- [Experiment procedure](README.md#experiment-procedure) and the [impact gate](../AI_WORKFLOWS.md#76-impact-gate).

## Build

1. Add the dependency and a `JEV_CLIENT = "http"` constant in `jev.py`, listed in `ai_steps`.
2. When it is `typesafe`, `evaluate` calls `TypeSafeClassifier` with `TYPESAFE_BASE_URL` pointed at Vercel AI Gateway and the existing key. The reservation, the usage record, the observer, the step name, and the screening guard stay around the call.
3. A 402 from the Gateway must still surface as a billing issue, and a malformed answer must still raise.

## Measure

A replay cannot test a transport, because replies are served before a request is sent. Run the panel of each stage 8b kept on Jev, and the committed `search_suggestions` panel whose judge also calls `evaluate` and reads its probabilities, live with each client and compare answers and probabilities case by case. Report differing answers, recorded input tokens per call for both, and the line count of `jev.py` before and after.

## Adopt when

Answers are identical apart from the variance a repeat of the baseline shows, usage is recorded on every attempt, the 402 test passes, and `jev.py` gets shorter. On adoption, delete the hand-written path. This swaps the client library behind one engine, so nothing is kept selectable.

## Leave alone

- Question wording and cutoffs.
- The model version pin.

## Owner actions

**Before merge**

- Give the agent the OpenAI and AI Gateway evaluation keys. A replay cannot test a transport, so the evidence is a live run of a committed panel with each client.
- Decide from the comparison: adopt, or keep the hand-written client.

**After merge**

- If adopted and the agent did not record locally, record again every committed recording made with a Jev engine, through Model regression on `main` with `check=record` and the `overrides` saved in that recording's report, and commit each artifact over the existing directory in a follow-up pull request.

**At deploy**

- If adopted, the image gains the `langchain-typesafe` dependency, and the worker needs `TYPESAFE_BASE_URL` pointed at Vercel AI Gateway. The pull request states the exact value. The rollback is reverting the pull request.

## Stop and report if

- The classifier hides per-attempt usage or retries internally.
- The Gateway endpoint is not compatible with the client.
- The step's baseline scorecard is older than the last change to that step. Rerun the baseline first.
